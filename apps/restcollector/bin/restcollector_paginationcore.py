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

"""Pure pagination logic of the restcollector input: the settings, and what
the next request is (or why paging stops) given the last response.

Nothing here imports splunklib or performs I/O. Python 3.9 as well as 3.13.

A response now steers the next request, so this module treats every value in
one as untrusted input:

* a next-page URL must be https:// and on the host and port of the first
  request, so the configured headers (which may hold an API key) can never be
  sent to a place an admin did not configure;
* every URL and cursor sent in a run is remembered (as a digest), so an API
  that hands the same value back cannot loop the run;
* a run is bounded by ``page_limit``, by the hard ceiling ``MAX_PAGES_PER_RUN``
  and by the paging time limit (``paging_time_limit``);
* no message, error or log line holds a URL, a cursor, a header or a body.
"""

import hashlib
import math
import re
import urllib.parse
from collections import namedtuple

import restcollector_core as core
import restcollector_schema as schema
import restcollector_template_core as template
from restcollector_core import SettingError

# ---------------------------------------------------------------- limits

PAGINATION_TYPES = schema.choices("pagination_type")
DEFAULT_PAGE_LIMIT = int(schema.default("page_limit"))
# The most pages one run fetches, even with page_limit = 0 ("all pages").
MAX_PAGES_PER_RUN = schema.bounds("page_limit")[1]
# How long one run keeps asking for pages: RUN_TIME_INTERVALS x interval, but not under the
# minimum (one slow page within the 600-second per-response limit must not end a run on its own)
# and not over the maximum. Without it a slow API could keep one run, and the collector's time
# range, going for hours.
RUN_TIME_INTERVALS = 3
MIN_RUN_PAGING_SECONDS = 600
MAX_RUN_PAGING_SECONDS = 3600
DEFAULT_RECORD_LIMIT = int(schema.default("record_limit"))
MAX_RECORD_LIMIT = schema.bounds("record_limit")[1]
MAX_START = schema.bounds("starting_offset")[1]
MAX_CURSOR_LENGTH = 8192
MAX_FIELD_NAME_LENGTH = schema.max_length("offset_field")
MAX_EXPRESSION_LENGTH = schema.max_length("last_page_expression")
# A Link header is parsed in one pass, but the parse is still bounded.
MAX_LINK_HEADER_BYTES = 64 * 1024

DEFAULT_NEXT_RELATION = schema.default("next_relation")

SETTING_NAMES = (
    "pagination_type", "response_attribute", "next_parameter", "page_limit",
    "last_page_expression",
    "next_relation", "current_relation", "offset_field", "starting_offset",
    "limit_field", "record_limit", "total_record_field", "page_field",
    "starting_page", "size_field", "total_page_field", "zero_based_index",
    "stop_on_empty_results",
)

# Same words everywhere a flag is read, any case.
_TRUE = ("1", "true", "yes", "t", "on")
_FALSE = ("0", "false", "no", "f", "off")
_RELATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,63}")
_URL_LIKE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://|[/?]")


class PageRefused(core.ResponseError):
    """A next-page value was refused. ``str()`` is fixed text, safe to log."""


Pagination = namedtuple("Pagination", [
    "type", "response_attribute", "next_parameter", "page_limit", "condition", "next_relation",
    "current_relation", "offset_field", "starting_offset", "limit_field",
    "record_limit", "total_record_field", "page_field", "starting_page",
    "size_field", "total_page_field", "zero_based_index", "stop_on_empty",
])

# ``url`` set: follow this URL. ``params``: paging parameters that replace
# same-named ones in the URL's query and in collect_params.
PageRequest = namedtuple("PageRequest", ["url", "params"])
# ``warning`` is True when paging stopped at a limit or a repeated value, so pages may be left.
# ``reason`` is the log line's text. ``at`` names the cause for the Inputs page, and ``certain`` is False when nothing
# the API sent shows that there was more, so the page must not claim missing data. ``absent`` is True when the first
# response had nothing at the next-page attribute (a null or empty value is not absent): a mistyped name looks like this.
Stop = namedtuple("Stop", ["reason", "warning", "at", "certain", "absent"], defaults=("", True, False))


# ------------------------------------------------------------- settings

def _text(raw, name):
    return core._text(raw, name)


def _whole(raw, name, low, high, default):
    text = _text(raw, name)
    if not text:
        return default
    message = "must be a whole number from %d to %d" % (low, high)
    if not re.fullmatch(r"[0-9]{1,13}", text):
        raise SettingError(name, message)
    number = int(text)
    if not low <= number <= high:
        raise SettingError(name, message)
    return number


def _flag(raw, name, default):
    text = _text(raw, name).lower()
    if not text:
        return default
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise SettingError(name, "must be true or false (1, 0, true, false, yes, no, t, f, on or off)")


def _check_chars(name, text):
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise SettingError(name, "must not contain control characters")


def _field(raw, name, default):
    """A parameter or response-field name: text, no control characters."""
    text = _text(raw, name)
    if not text:
        return default
    if len(text) > MAX_FIELD_NAME_LENGTH:
        raise SettingError(name, "must be at most %d characters" % MAX_FIELD_NAME_LENGTH)
    _check_chars(name, text)
    if core.has_surrogate(text):
        raise SettingError(name, core.UNPAIRED)
    return text


def _parameter_name(raw, name):
    """The request parameter that carries a next-page value: optional, blank
    means unset. Whitespace of any kind (a no-break space, a line separator),
    control characters (C0, DEL and C1), ``=`` and ``&`` are refused so the
    name cannot become a second parameter or break a log line; brackets and
    non-ASCII letters are fine, urlencode carries them. The message never
    holds the value."""
    text = _text(raw, name)
    if not text:
        return ""
    if len(text) > MAX_FIELD_NAME_LENGTH:
        raise SettingError(name, "must be at most %d characters" % MAX_FIELD_NAME_LENGTH)
    # A lone surrogate passes every other check but cannot be encoded as
    # UTF-8, so it would fail every run with an unexplained UnicodeEncodeError.
    if any(c.isspace() or c in "=&" or ord(c) < 32 or 127 <= ord(c) <= 159
           or 0xD800 <= ord(c) <= 0xDFFF for c in text):
        raise SettingError(name, "must be a request parameter name such as cursor: no spaces, "
                                 "'=', '&' or control characters")
    return text


def _dotted(raw, name, required):
    text = _text(raw, name)
    if not text:
        if required:
            raise SettingError(name, "is required for this pagination_type")
        return ""
    if len(text) > core.MAX_DATA_FIELD_LENGTH:
        raise SettingError(name, "must be at most %d characters" % core.MAX_DATA_FIELD_LENGTH)
    _check_chars(name, text)
    if any(not part for part in text.split(".")):
        raise SettingError(name, "must be a dotted path such as meta.paging.next with no empty part")
    return text


def _relation(raw, name, default):
    text = _text(raw, name)
    if not text:
        return default
    if not _RELATION.fullmatch(text):
        raise SettingError(name, "must be a link relation such as next: letters, digits, "
                                 "dots and hyphens, up to 64 characters")
    return text.lower()


def parse_pagination(raw, prefix=""):
    """Validate the pagination settings of one collector, or (with
    ``prefix="discover_"``) the copy discover has of each of them. Errors name
    the prefixed setting.

    Only the settings of the chosen ``pagination_type`` are read; a setting
    left over from another type is ignored (as ``collect_verb`` is when the
    method is not other). Raises ``SettingError`` naming the setting, never
    its value.
    """
    if prefix:
        raw = {name: raw.get(prefix + name) for name in SETTING_NAMES}
        try:
            return parse_pagination(raw)
        except SettingError as exc:
            raise SettingError(prefix + exc.setting, exc.message)
    kind = _text(raw, "pagination_type").lower() or "none"
    if kind not in PAGINATION_TYPES:
        raise SettingError("pagination_type", "must be one of %s" % ", ".join(PAGINATION_TYPES))

    values = dict(
        response_attribute="", next_parameter="", page_limit=DEFAULT_PAGE_LIMIT, condition=None,
        next_relation=DEFAULT_NEXT_RELATION, current_relation="", offset_field="offset",
        starting_offset=1, limit_field="limit", record_limit=DEFAULT_RECORD_LIMIT,
        total_record_field="", page_field="page", starting_page=1, size_field="size",
        total_page_field="", zero_based_index=False, stop_on_empty=True)
    if kind == "none":
        return Pagination(kind, **values)

    values["page_limit"] = _whole(raw, "page_limit", 0, MAX_PAGES_PER_RUN, DEFAULT_PAGE_LIMIT)
    values["stop_on_empty"] = _flag(raw, "stop_on_empty_results", True)

    if kind == "response_body":
        values["response_attribute"] = _dotted(raw, "response_attribute", True)
        values["next_parameter"] = _parameter_name(raw, "next_parameter")
        expression = _text(raw, "last_page_expression")
        if expression:
            if len(expression) > MAX_EXPRESSION_LENGTH:
                raise SettingError("last_page_expression",
                                   "must be at most %d characters" % MAX_EXPRESSION_LENGTH)
            try:
                values["condition"] = template.parse_condition(expression)
            except template.TemplateError as exc:
                raise SettingError("last_page_expression",
                                   "position %d: %s" % (exc.position, exc.reason))
    elif kind == "response_header":
        name = _text(raw, "response_attribute")
        if not name:
            raise SettingError("response_attribute", "is required for this pagination_type")
        if len(name) > MAX_FIELD_NAME_LENGTH or not core.HEADER_NAME.fullmatch(name):
            raise SettingError("response_attribute", "must be a response header name such as "
                                                     "X-Next-Page")
        values["response_attribute"] = name
        values["next_parameter"] = _parameter_name(raw, "next_parameter")
    elif kind == "rfc5988":
        values["next_relation"] = _relation(raw, "next_relation", DEFAULT_NEXT_RELATION)
        values["current_relation"] = _relation(raw, "current_relation", "")
    else:
        zero_based = _flag(raw, "zero_based_index", False)
        values["zero_based_index"] = zero_based
        start_default = 0 if zero_based else 1
        values["record_limit"] = _whole(raw, "record_limit", 1, MAX_RECORD_LIMIT,
                                        DEFAULT_RECORD_LIMIT)
        values["total_record_field"] = _dotted(raw, "total_record_field", False)
        if kind == "offset_limit":
            values["offset_field"] = _field(raw, "offset_field", "offset")
            values["limit_field"] = _field(raw, "limit_field", "limit")
            if values["offset_field"] == values["limit_field"]:
                raise SettingError("limit_field", "must differ from offset_field")
            values["starting_offset"] = _whole(raw, "starting_offset", 0, MAX_START, start_default)
        else:
            values["page_field"] = _field(raw, "page_field", "page")
            values["size_field"] = _field(raw, "size_field", "size")
            if values["page_field"] == values["size_field"]:
                raise SettingError("size_field", "must differ from page_field")
            values["starting_page"] = _whole(raw, "starting_page", 0, MAX_START, start_default)
            values["total_page_field"] = _dotted(raw, "total_page_field", False)
    return Pagination(kind, **values)


# ------------------------------------------------------- headers, links

def header_value(headers, name):
    """The value of a response header, matched without regard to case; a header
    sent more than once is joined with ", " (RFC 9110). ``None`` if absent."""
    wanted = name.lower()
    found = [value for key, value in headers if key.lower() == wanted]
    return ", ".join(found) if found else None


def _split_outside(text, separator, angles):
    """Split on ``separator`` outside quoted strings (and, for a Link header's
    elements, outside ``<...>``), in one pass."""
    parts, start, quoted, bracketed, escaped = [], 0, False, False, False
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif bracketed:
            if char == ">":
                bracketed = False
        elif char == '"':
            quoted = True
        elif angles and char == "<":
            bracketed = True
        elif char == separator:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return parts


def _unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        return re.sub(r"\\(.)", r"\1", value[1:-1])
    return value


def parse_links(text):
    """``[(reference, {relation, ...})]`` from a Link header (RFC 8288).

    Malformed entries are skipped. Relation types are compared in lower case.
    """
    if len(text.encode("utf-8", "replace")) > MAX_LINK_HEADER_BYTES:
        raise core.ResponseError("the Link header is larger than %d KiB"
                                 % (MAX_LINK_HEADER_BYTES // 1024))
    links = []
    for element in _split_outside(text, ",", True):
        element = element.strip()
        if not element.startswith("<"):
            continue
        end = element.find(">")
        if end < 0:
            continue
        reference = element[1:end].strip()
        relations = None
        for parameter in _split_outside(element[end + 1:], ";", False):
            name, equals, value = parameter.partition("=")
            if equals and name.strip().lower() == "rel":
                # The first rel counts; later ones are ignored (RFC 8288).
                relations = {item.lower() for item in _unquote(value).split()}
                break
        if reference and relations:
            links.append((reference, relations))
    return links


def _link(links, relation):
    for reference, relations in links:
        if relation in relations:
            return reference
    return None


# ---------------------------------------------------------------- pager

def first_page(pagination):
    """The paging parameters of the first request (offset and page types)."""
    p = pagination
    if p.type == "offset_limit":
        return PageRequest(None, [(p.offset_field, str(p.starting_offset)),
                                  (p.limit_field, str(p.record_limit))])
    if p.type == "page_size":
        return PageRequest(None, [(p.page_field, str(p.starting_page)),
                                  (p.size_field, str(p.record_limit))])
    return None


def _digest(*parts):
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.digest()


def _origin(url):
    parts = urllib.parse.urlsplit(url)
    return (parts.hostname or "").lower(), parts.port or 443


def _normal(url):
    """The URL with the spellings that mean the same thing folded together
    (host case, the default port, the fragment), for the repeat guard."""
    parts = urllib.parse.urlsplit(url)
    host, port = _origin(url)
    netloc = host if port == 443 else "%s:%d" % (host, port)
    if ":" in host:
        netloc = "[%s]%s" % (host, "" if port == 443 else ":%d" % port)
    return urllib.parse.urlunsplit(("https", netloc, parts.path, parts.query, ""))


def _whole_number(value):
    """A total read from a response: a whole number, or None when absent or
    not one (the other stop rules still apply)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    # json.loads accepts Infinity, NaN and 1e400 (infinity); int() of those
    # raises, which would fail the run on a total it should only ignore.
    if isinstance(value, float) and math.isfinite(value) and value == int(value):
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,15}", value.strip()):
        return int(value.strip())
    return None


def paging_time_limit(interval):
    """Seconds a run with this ``interval`` may keep asking for pages."""
    return int(min(max(RUN_TIME_INTERVALS * int(interval), MIN_RUN_PAGING_SECONDS),
                   MAX_RUN_PAGING_SECONDS))


class TimeLimit(object):
    """The paging time limit of one run: ``seconds`` from ``started`` on ``clock``.

    The clock is passed in so nothing in this module reads time itself.
    """

    def __init__(self, seconds, started, clock):
        self.seconds = seconds
        self._started = started
        self._clock = clock

    def elapsed(self):
        return self._clock() - self._started


class Pager(object):
    """The pagination state of one run. One instance per run; not shared."""

    def __init__(self, pagination, first_url, first_pairs=(), url_setting="collect_url", prefix="",
                 time_limit=None):
        self.p = pagination
        self._time_limit = time_limit
        # Which settings the messages name: discover has its own copy of each.
        self._url_setting = url_setting
        self._prefix = prefix
        self.pages = 0
        self._origin = _origin(first_url)
        self._seen = {_digest("url", _normal(first_url))}
        self._cursor_name = self._name_of_cursor()
        # What the first request already sent under the cursor's own name
        # counts as a value used: an API that hands it back would loop.
        for name, value in first_pairs:
            if name == self._cursor_name:
                self._seen.add(_digest("cursor", name, value))
        self._position = (pagination.starting_offset if pagination.type == "offset_limit"
                          else pagination.starting_page)

    def _name_of_cursor(self):
        p = self.p
        if p.type in ("response_body", "response_header") and p.next_parameter:
            return p.next_parameter
        if p.type == "response_body":
            # The text behind the last dot, also when a key holds dots
            # (@odata.nextLink sends nextLink=): the name comes from the setting
            # alone, never from which keys a response happens to hold.
            return p.response_attribute.split(".")[-1]
        if p.type == "response_header":
            return p.response_attribute
        return None

    # -- the stop rules ------------------------------------------------

    def _limit_reached(self, certain=True):
        limit = self.p.page_limit or MAX_PAGES_PER_RUN
        if self.pages < min(limit, MAX_PAGES_PER_RUN):
            return self._time_limit_reached(certain)
        which = (self._prefix + "page_limit" if self.p.page_limit and self.p.page_limit <= MAX_PAGES_PER_RUN
                 else "the %d-page ceiling per run" % MAX_PAGES_PER_RUN)
        return Stop("stopped after %d page%s (%s); the API had more pages, which this run did "
                    "not collect" % (self.pages, "" if self.pages == 1 else "s", which), True,
                    which, certain)

    def _time_limit_reached(self, certain):
        if self._time_limit is None:
            return None
        elapsed = self._time_limit.elapsed()
        if elapsed < self._time_limit.seconds:
            return None
        return Stop("stopped after %d page%s, %d s into the run (the %d-second paging limit per run); "
                    "the API had more pages, which this run did not collect"
                    % (self.pages, "" if self.pages == 1 else "s", int(elapsed),
                       self._time_limit.seconds), True,
                    "the %d-second paging limit per run" % self._time_limit.seconds, certain)

    @staticmethod
    def _last():
        return Stop("last page reached", False)

    def _nothing_there(self):
        return self._last()._replace(absent=self.pages == 1)

    def advance(self, request_url, data, headers, record_count):
        """What follows the page just collected: a ``PageRequest`` or a ``Stop``.

        ``data`` is the parsed JSON body (``None`` when it was not JSON),
        ``headers`` a list of ``(name, value)``, ``record_count`` the number of
        records the page held. Raises ``core.ResponseError`` (``PageRefused``)
        for a value that must fail the run.
        """
        p = self.p
        self.pages += 1
        if p.stop_on_empty and record_count == 0:
            return self._last()
        if p.type == "response_body":
            context = data if isinstance(data, dict) else {}
            if p.condition is not None and p.condition.evaluate(context) is True:
                return self._last()
            found = template.read_path(context, p.response_attribute)
            if found is template.MISSING:
                return self._nothing_there()
            return self._follow_value(request_url, self._value_text(found))
        if p.type == "response_header":
            found = header_value(headers, p.response_attribute)
            if found is None:
                return self._nothing_there()
            return self._follow_value(request_url, self._value_text(found))
        if p.type == "rfc5988":
            return self._follow_link(request_url, headers)
        return self._follow_count(data, record_count)

    # -- per type ------------------------------------------------------

    def _value_text(self, value):
        """The next-page value as text, '' for none; refuses what is not
        text or a whole number rather than guessing what it means."""
        if value is None:
            return ""
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise PageRefused("%sresponse_attribute holds a value that is not text or a whole "
                              "number; the run was stopped" % self._prefix)
        text = template.to_text(value).strip()
        if len(text) > MAX_CURSOR_LENGTH:
            raise PageRefused("the next-page value is longer than %d characters; the run was "
                              "stopped" % MAX_CURSOR_LENGTH)
        # JSON may spell a lone surrogate ("\ud800"); it cannot be sent as
        # UTF-8, and would otherwise fail the next request with an unexplained
        # UnicodeEncodeError.
        if any(0xD800 <= ord(c) <= 0xDFFF for c in text):
            raise PageRefused("the next-page value is not valid text (it holds an unpaired "
                              "surrogate); the run was stopped")
        return text

    def _follow_value(self, request_url, text):
        if not text:
            return self._last()
        limited = self._limit_reached()
        if limited:
            asked = (self._asked_url(request_url, text) if _URL_LIKE.match(text)
                     else _digest("cursor", self._cursor_name, text) in self._seen)
            return limited._replace(certain=False) if asked else limited
        if _URL_LIKE.match(text):
            return self._follow_url(request_url, text)
        digest = _digest("cursor", self._cursor_name, text)
        if digest in self._seen:
            return self._repeat()
        self._seen.add(digest)
        return PageRequest(None, [(self._cursor_name, text)])

    def _follow_link(self, request_url, headers):
        value = header_value(headers, "Link")
        links = parse_links(value) if value else []
        target = _link(links, self.p.next_relation)
        if not target:
            return self._last()
        current = _link(links, self.p.current_relation) if self.p.current_relation else None
        again = bool(current) and self._same_page(request_url, current, target)
        limited = self._limit_reached()
        if limited:
            asked = again or self._asked_url(request_url, target)
            return limited._replace(certain=False) if asked else limited
        if again:
            return self._repeat()
        return self._follow_url(request_url, target)

    def _asked_url(self, request_url, reference):
        """True when the next-page URL was already requested. Asked at a limit only: some APIs
        name such a URL on their last page, so the limit must not claim there was more. A URL
        that cannot be read is no repeat; nothing is requested at a limit, so it is not refused
        here either."""
        try:
            return _digest("url", _normal(self._resolve(request_url, reference))) in self._seen
        except (ValueError, PageRefused):
            return False

    def _same_page(self, request_url, current, target):
        """True when the current and next links name the same page. A link
        that is not a valid URL (a port that is not a number, say) names no
        page here; the next link still goes through every check in
        ``_follow_url``, which refuses it with a fixed message."""
        try:
            return _normal(self._resolve(request_url, current)) == _normal(
                self._resolve(request_url, target))
        except (ValueError, PageRefused):
            return False

    def _follow_count(self, data, record_count):
        p = self.p
        if record_count < p.record_limit:
            return self._last()
        body = data if isinstance(data, dict) else {}
        total_pages = None
        total = _whole_number(template.lookup_path(body, p.total_record_field)) \
            if p.total_record_field else None
        if p.type == "offset_limit":
            covered = self._position - p.starting_offset + p.record_limit
            step = p.record_limit
        else:
            done = self._position - p.starting_page + 1
            covered = done * p.record_limit
            step = 1
            total_pages = _whole_number(template.lookup_path(body, p.total_page_field)) \
                if p.total_page_field else None
            if total_pages is not None and done >= total_pages:
                return self._last()
        if total is not None and covered >= total:
            return self._last()
        # A full page with no total may be the last one: then a limit does not prove that
        # records were left.
        limited = self._limit_reached(certain=total is not None or total_pages is not None)
        if limited:
            return limited
        self._position += step
        if p.type == "offset_limit":
            return PageRequest(None, [(p.offset_field, str(self._position)),
                                      (p.limit_field, str(p.record_limit))])
        return PageRequest(None, [(p.page_field, str(self._position)),
                                  (p.size_field, str(p.record_limit))])

    # -- URLs ----------------------------------------------------------

    @staticmethod
    def _resolve(request_url, reference):
        try:
            return urllib.parse.urldefrag(urllib.parse.urljoin(request_url, reference))[0]
        except ValueError:
            raise PageRefused("the next-page URL was refused: it is not a valid URL")

    def _follow_url(self, request_url, reference):
        url = self._resolve(request_url, reference)
        try:
            scheme = urllib.parse.urlsplit(url).scheme.lower()
        except ValueError:
            raise PageRefused("the next-page URL was refused: it is not a valid URL")
        if scheme != "https":
            raise PageRefused("the next-page URL was refused: it is not an https:// URL")
        try:
            core.check_https_url(url, "next-page URL")
            same = _origin(url) == self._origin
        except SettingError:
            raise PageRefused("the next-page URL was refused: it is not a valid https:// URL")
        if not same:
            raise PageRefused("the next-page URL was refused: it is not on the host and port "
                              "of %s" % self._url_setting)
        digest = _digest("url", _normal(url))
        if digest in self._seen:
            return self._repeat()
        self._seen.add(digest)
        return PageRequest(url, [])

    @staticmethod
    def _repeat():
        # Not certain: some APIs repeat the value on their last page.
        return Stop("the next-page value repeated one already requested; stopped to avoid a "
                    "loop", True, "a repeated next-page value", False)


def incomplete_text(stops=(), total=None, discover=None):
    """What the Inputs page says of a successful run that stopped at a limit or a repeated
    next-page value, "" when none did.

    ``stops`` are the collect Stops that warn: one at most, or one per discovered item that
    stopped, with ``total`` the number of items (None without discover). ``discover`` is the
    discover request's own Stop. Built from fixed words, setting names and numbers only, so
    it can hold nothing the API sent.
    """
    parts = []
    if discover is not None:
        parts.append("discover stopped at %s" % discover.at)
    if stops:
        causes = []
        for stop in stops:
            if stop.at not in causes:
                causes.append(stop.at)
        listed = causes[-1]
        if len(causes) > 1:
            listed = "%s or %s" % (", ".join(causes[:-1]), listed)
        if total is not None:
            listed = "%d of %d discovered item%s stopped at %s" % (
                len(stops), total, "" if total == 1 else "s", listed)
        else:
            listed = "stopped at %s" % listed
        parts.append(listed)
    if not parts:
        return ""
    certain = any(stop.certain for stop in list(stops) + [discover] if stop is not None)
    return "%s: %s" % ("Incomplete" if certain else "Possibly incomplete", "; ".join(parts))
