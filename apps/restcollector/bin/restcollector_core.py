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

"""Pure logic of the restcollector input: settings, requests and records.

Nothing here imports splunklib or performs I/O, so it is unit tested without
Splunk. Python 3.9 as well as 3.13: no ``match``, no ``X | Y`` annotations.

Two rules run through the whole module:

* A message that can reach a log, an error or an event never holds a setting's
  value, any part of the URL, a header or a body. A URL path can hold an
  account id or a token, and an exception's own text (a certificate error
  names the host) is never used: ``describe_error`` maps classes to fixed text.
* Every setting is validated where it enters. ``parse_settings`` runs when the
  stanza is saved (the scheme's external validation) and again on every run,
  because a stanza edited by hand in inputs.conf skips the first.
"""

import hashlib
import http.client
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
from collections import namedtuple

# ---------------------------------------------------------------- limits

MAX_URL_LENGTH = 8192
MAX_BODY_LENGTH = 65536
MAX_PAIRS = {"collect_params": 100, "collect_headers": 50}
MAX_NAME_LENGTH = 256
MAX_VALUE_LENGTH = 8192
MAX_DATA_FIELD_LENGTH = 1024
# One year: far beyond any sensible poll, short of absurd values.
MAX_INTERVAL = 365 * 24 * 3600

DEFAULT_METHOD = "get"
DEFAULT_TIMEOUT = 30
MIN_TIMEOUT = 1
MAX_TIMEOUT = 300
DEFAULT_INTERVAL = 300

# The response is read into memory, so it is capped. Fixed rather than a
# setting: truncated JSON cannot be split into records, so a partial read has
# no safe meaning, and one more setting is one more thing to validate.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_RESPONSE_MIB = 16
MAX_REDIRECTS = 5
# The codes urllib follows. Any other 3xx (304 Not Modified, 300, 305) is an
# answer, not a redirect, and is reported as its status.
REDIRECT_CODES = (301, 302, 303, 307, 308)

METHODS = ("get", "post", "post_with_body", "other")
# TRACE and CONNECT are left out on purpose: neither collects data.
VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")

# Credentials belong in storage/passwords, not in a plain inputs.conf; the
# others are set by the request itself and a second copy would split the
# message in two (request smuggling).
REFUSED_HEADERS = (
    "authorization", "proxy-authorization", "cookie",
    "host", "content-length", "transfer-encoding", "connection",
)

HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
# What XML 1.0 cannot carry: one such character makes splunkd reject the whole
# stream, so each is replaced rather than the record dropped.
XML_UNSAFE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")
REPLACEMENT = "�"

# The input's own User-Agent, unless the admin sets one.
USER_AGENT = "restcollector/1.0"
DEFAULT_ACCEPT = "application/json, */*;q=0.5"

SETTING_NAMES = (
    "collect_url", "collect_method", "collect_verb", "collect_body",
    "collect_params", "collect_headers", "request_timeout", "data_field",
    "interval",
)


# ---------------------------------------------------------------- errors

class SettingError(ValueError):
    """A setting is wrong. The text names the setting and never its value."""

    def __init__(self, setting, message):
        ValueError.__init__(self, "%s: %s" % (setting, message))
        self.setting = setting
        self.message = message


class ResponseError(Exception):
    """The response cannot be turned into records. ``str()`` is safe to log."""


class HTTPStatusError(Exception):
    def __init__(self, status):
        Exception.__init__(self, "HTTP %d" % status)
        self.status = status


class ResponseTooLarge(Exception):
    pass


class RedirectRefused(Exception):
    pass


# --------------------------------------------------------------- settings

Settings = namedtuple("Settings", [
    "collect_url", "method", "verb", "body", "params", "headers",
    "timeout", "data_field", "interval",
])

PreparedRequest = namedtuple("PreparedRequest", ["method", "url", "headers", "body"])


def _text(raw, name):
    """The stripped text of a setting; a missing or blank one is ''."""
    value = raw.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SettingError(name, "must be text")
    return value.strip()


def check_https_url(url, setting="collect_url"):
    """Refuse anything that is not a plain ``https://host...`` URL.

    Used when a stanza is saved, again on the URL after ``${...}`` is
    replaced, and on every redirect target. The messages never repeat the URL.
    """
    if not isinstance(url, str) or not url.strip():
        raise SettingError(setting, "is required: the https:// URL to call")
    if len(url) > MAX_URL_LENGTH:
        raise SettingError(setting, "must be at most %d characters" % MAX_URL_LENGTH)
    for char in url:
        if ord(char) <= 32 or ord(char) >= 127:
            raise SettingError(
                setting, "must not contain spaces, control characters or non-ASCII "
                "characters; percent-encode them (for example %20)")
    if "\\" in url:
        raise SettingError(setting, "must not contain a backslash")
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for a port that is not a number
    except ValueError:
        raise SettingError(setting, "is not a valid URL")
    if parts.scheme.lower() != "https":
        raise SettingError(setting, "must start with https:// (plain http and other schemes are refused)")
    if not host:
        raise SettingError(setting, "must name a host after https://")
    try:
        # A host with an empty or over-long label cannot be sent at all.
        host.encode("idna")
    except UnicodeError:
        raise SettingError(setting, "must name a valid host name")
    if "@" in parts.netloc:
        raise SettingError(setting, "must not contain a user name or password; "
                                    "credentials are not accepted in the URL")
    if "#" in url:
        raise SettingError(setting, "must not contain a #fragment")
    return url


def _check_text_chars(setting, text, what):
    for char in text:
        if char in "\r\n\x00":
            raise SettingError(setting, "%s must not contain a line break or NUL character" % what)


def parse_pairs(raw_text, setting):
    """Parse ``collect_params`` / ``collect_headers``: a JSON array of
    ``{"name": ..., "value": ...}`` objects, in order. Returns ``[(name, value)]``.
    """
    text = (raw_text or "").strip()
    if not text:
        return []
    shape = 'must be a JSON array of {"name": "...", "value": "..."} objects'
    try:
        items = json.loads(text)
    except (ValueError, RecursionError):
        raise SettingError(setting, shape)
    if not isinstance(items, list):
        raise SettingError(setting, shape)
    limit = MAX_PAIRS[setting]
    if len(items) > limit:
        raise SettingError(setting, "may hold at most %d entries" % limit)
    headers = setting == "collect_headers"
    pairs = []
    seen = set()
    for position, item in enumerate(items, 1):
        where = "entry %d" % position
        if not isinstance(item, dict) or set(item) != {"name", "value"}:
            raise SettingError(setting, "%s: %s" % (where, shape))
        name, value = item["name"], item["value"]
        if not isinstance(name, str) or not isinstance(value, str):
            raise SettingError(setting, '%s: "name" and "value" must both be text '
                                        '(put numbers in quotes)' % where)
        name = name.strip()
        if headers:
            value = value.strip()
        if not name or len(name) > MAX_NAME_LENGTH:
            raise SettingError(setting, "%s: the name must be 1 to %d characters"
                               % (where, MAX_NAME_LENGTH))
        if len(value) > MAX_VALUE_LENGTH:
            raise SettingError(setting, "%s: the value must be at most %d characters"
                               % (where, MAX_VALUE_LENGTH))
        _check_text_chars(setting, name, "%s: the name" % where)
        _check_text_chars(setting, value, "%s: the value" % where)
        if headers:
            if not HEADER_NAME.match(name):
                raise SettingError(setting, "%s: the name is not a valid header name" % where)
            if name.lower() in REFUSED_HEADERS:
                raise SettingError(
                    setting, "%s: this header is not accepted (credentials do not belong in "
                    "a plain input; Authorization, Proxy-Authorization and Cookie are refused, and "
                    "Host, Content-Length, Transfer-Encoding and Connection are set by the "
                    "request itself)" % where)
            if name.lower() in seen:
                raise SettingError(setting, "%s: this header is listed twice" % where)
            seen.add(name.lower())
            if any(ord(c) > 126 or (ord(c) < 32 and c != "\t") for c in value):
                raise SettingError(setting, "%s: the value must use printable ASCII characters" % where)
        pairs.append((name, value))
    return pairs


def parse_settings(raw):
    """Validate every setting of one collector and return ``Settings``.

    ``raw`` maps setting names to the text Splunk holds. Raises
    ``SettingError`` naming the first setting that is wrong.
    """
    url = _text(raw, "collect_url")
    check_https_url(url, "collect_url")

    method = _text(raw, "collect_method").lower() or DEFAULT_METHOD
    if method not in METHODS:
        raise SettingError("collect_method", "must be one of %s" % ", ".join(METHODS))

    verb = _text(raw, "collect_verb").upper()
    if method == "other":
        if not verb:
            raise SettingError("collect_verb", "is required when collect_method is other; "
                                               "use one of %s" % ", ".join(VERBS))
        if verb not in VERBS:
            raise SettingError("collect_verb", "must be one of %s" % ", ".join(VERBS))
    else:
        # Left over from a form switched away from "other": harmless, so ignored.
        verb = ""

    body = raw.get("collect_body")
    if body is None:
        body = ""
    if not isinstance(body, str):
        raise SettingError("collect_body", "must be text")
    if len(body) > MAX_BODY_LENGTH:
        raise SettingError("collect_body", "must be at most %d characters" % MAX_BODY_LENGTH)
    if "\x00" in body:
        raise SettingError("collect_body", "must not contain a NUL character")

    params = parse_pairs(_text(raw, "collect_params"), "collect_params")
    headers = parse_pairs(_text(raw, "collect_headers"), "collect_headers")

    timeout_text = _text(raw, "request_timeout")
    if not timeout_text:
        timeout = DEFAULT_TIMEOUT
    else:
        timeout_message = ("must be a whole number of seconds from %d to %d"
                           % (MIN_TIMEOUT, MAX_TIMEOUT))
        if not re.fullmatch(r"[0-9]{1,6}", timeout_text):
            raise SettingError("request_timeout", timeout_message)
        timeout = int(timeout_text)
        if not MIN_TIMEOUT <= timeout <= MAX_TIMEOUT:
            raise SettingError("request_timeout", timeout_message)

    data_field = _text(raw, "data_field")
    if len(data_field) > MAX_DATA_FIELD_LENGTH:
        raise SettingError("data_field", "must be at most %d characters" % MAX_DATA_FIELD_LENGTH)
    if data_field:
        if any(ord(c) < 32 or ord(c) == 127 for c in data_field):
            raise SettingError("data_field", "must not contain control characters")
        if any(not segment for segment in data_field.split(".")):
            raise SettingError("data_field", "must be a dotted path such as data.items "
                                             "with no empty part; leave it blank when the body "
                                             "itself holds the records")

    interval_text = _text(raw, "interval")
    if not interval_text:
        interval = DEFAULT_INTERVAL
    else:
        interval_message = ("must be a whole number of seconds from 1 to %d; "
                            "a cron schedule is not supported" % MAX_INTERVAL)
        if not re.fullmatch(r"[0-9]{1,9}", interval_text):
            raise SettingError("interval", interval_message)
        interval = int(interval_text)
        if not 1 <= interval <= MAX_INTERVAL:
            raise SettingError("interval", interval_message)

    return Settings(url, method, verb, body, params, headers, timeout, data_field, interval)


# ------------------------------------------------------------- time range

def usable_previous(previous, now):
    """True when a saved range end can be continued from."""
    return (isinstance(previous, int) and not isinstance(previous, bool)
            and 0 <= previous <= now)


def time_range(previous, now, interval):
    """``(earliest, latest)`` in whole epoch seconds.

    A run starts where the last successful one ended; the first run (or one
    with no usable saved value) covers one ``interval`` back from ``now``.
    """
    now = int(now)
    if usable_previous(previous, now):
        return previous, now
    return now - int(interval), now


def substitute(text, earliest, latest):
    """Replace exactly ``${earliest}`` and ``${latest}``; any other text, including
    any other ``${...}``, is left as typed. Literal replacement: nothing is evaluated."""
    return text.replace("${earliest}", str(earliest)).replace("${latest}", str(latest))


# ---------------------------------------------------------------- request

def build_request(settings, earliest, latest):
    """The request one run sends, with ``${earliest}``/``${latest}`` replaced.

    A parameter whose name already appears in the URL's own query is dropped,
    so the URL's value wins.
    """
    url = substitute(settings.collect_url, earliest, latest)
    # Checked again after substitution; nothing may turn the URL into a
    # non-https one.
    check_https_url(url, "collect_url")
    parts = urllib.parse.urlsplit(url)
    url_names = {name for name, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)}
    params = []
    for name, value in settings.params:
        name = substitute(name, earliest, latest)
        if name in url_names:
            continue
        params.append((name, substitute(value, earliest, latest)))

    headers = [(name, substitute(value, earliest, latest)) for name, value in settings.headers]
    present = {name.lower() for name, _ in headers}
    method = settings.verb if settings.method == "other" else "GET" if settings.method == "get" else "POST"
    body = None
    default_type = None

    if settings.method == "post":
        body = urllib.parse.urlencode(params).encode("utf-8")
        default_type = "application/x-www-form-urlencoded"
    else:
        if params:
            query = urllib.parse.urlencode(params)
            query = "%s&%s" % (parts.query, query) if parts.query else query
            url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
        if settings.method in ("post_with_body", "other") and (
                settings.body or settings.method == "post_with_body"):
            text = substitute(settings.body, earliest, latest)
            body = text.encode("utf-8")
            default_type = ("application/json" if text.lstrip()[:1] in ("{", "[")
                            else "text/plain; charset=utf-8")
    if body is not None and "content-type" not in present:
        headers.append(("Content-Type", default_type))
    if "user-agent" not in present:
        headers.append(("User-Agent", USER_AGENT))
    if "accept" not in present:
        headers.append(("Accept", DEFAULT_ACCEPT))
    return PreparedRequest(method, url, headers, body)


# ---------------------------------------------------------------- response

def _charset(content_type):
    match = re.search(r"charset\s*=\s*\"?([A-Za-z0-9_.:-]+)", content_type or "", re.I)
    return match.group(1) if match else "utf-8"


def clean_text(text):
    """Replace what XML cannot carry (see XML_UNSAFE)."""
    return XML_UNSAFE.sub(REPLACEMENT, text)


def _walk(value, path):
    """The value at a dotted ``path``; a number picks a list element."""
    for segment in path.split("."):
        if isinstance(value, dict) and segment in value:
            value = value[segment]
        elif isinstance(value, list) and segment.isascii() and segment.isdigit() and int(segment) < len(value):
            value = value[int(segment)]
        else:
            raise ResponseError("data_field was not found in the response; check the "
                                "setting against the response's structure")
    return value


def iter_records(body, content_type, data_field):
    """Event texts for one response body (bytes), as an iterator.

    JSON: one event per record, each re-serialised as compact JSON.
    ``data_field`` (a dotted path) names the key holding the records; blank
    means the body itself is the array of records or the single record. Anything
    that is not JSON is one raw event. An empty result is a valid answer.

    Decoding, parsing and ``data_field`` are settled before this returns, so a
    response that cannot be used raises here and nothing is written. The
    records are serialised one at a time as they are consumed: a 16 MiB body of
    tiny records parses to millions of objects, and holding every serialised
    copy at once as well took the peak from about 450 MiB to 750 MiB.
    """
    charset = _charset(content_type)
    if charset.lower().replace("_", "-") in ("utf-8", "utf8"):
        charset = "utf-8-sig"
    try:
        text = body.decode(charset)
    except LookupError:
        raise ResponseError("the response declares a character set that is not known")
    except UnicodeDecodeError:
        raise ResponseError("the response is not valid text in its character set (%s)"
                            % ("UTF-8" if charset == "utf-8-sig" else "the declared one"))
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raw = text.strip()
        return iter([clean_text(raw)] if raw else [])
    if data_field:
        data = _walk(data, data_field)
    if data is None:
        return iter([])
    records = data if isinstance(data, list) else [data]
    return (clean_text(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            for record in records)


def extract_records(body, content_type, data_field):
    """``iter_records`` as a list, for callers that want every record at once."""
    return list(iter_records(body, content_type, data_field))


# ------------------------------------------------------------------ state

def encode_state(latest):
    """The checkpoint text: where the next run's range starts."""
    return json.dumps({"version": 1, "latest": int(latest)})


def decode_state(text):
    """The saved range end, or None for anything unreadable."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    latest = data.get("latest")
    if isinstance(latest, bool) or not isinstance(latest, int):
        return None
    return latest


def checkpoint_name(stanza):
    """A file name for a stanza: its hash, so no stanza text becomes a path."""
    return hashlib.sha256(stanza.encode("utf-8", "replace")).hexdigest() + ".json"


def display_name(stanza):
    """The collector name for a log line: the part after ``restcollector://``,
    with anything unprintable replaced."""
    name = stanza.split("://", 1)[-1]
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in name)[:100]


# ------------------------------------------------------------ error text

def describe_error(exc):
    """Fixed text for a failure, naming what to check. Never ``str(exc)``:
    a certificate error holds the host name and an HTTP error can hold a URL."""
    if isinstance(exc, SettingError):
        return str(exc)
    if isinstance(exc, ResponseError):
        return str(exc)
    if isinstance(exc, HTTPStatusError):
        return "the server answered HTTP %d" % exc.status
    if isinstance(exc, ResponseTooLarge):
        return ("the response is larger than the %d MiB limit; nothing was indexed"
                % MAX_RESPONSE_MIB)
    if isinstance(exc, RedirectRefused):
        return ("a redirect was not followed (its target was missing or not an https:// "
                "URL, the request could not safely be sent again, or there were more "
                "than %d redirects)" % MAX_REDIRECTS)
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in REDIRECT_CODES:
            return describe_error(RedirectRefused())
        return "the server answered HTTP %d" % exc.code
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, BaseException):
            return describe_error(reason)
        return "the request could not be made"
    if isinstance(exc, ssl.SSLError):
        return ("the TLS connection failed or the server's certificate was not trusted; "
                "check the certificate chain and the host name")
    if isinstance(exc, socket.timeout) or isinstance(exc, TimeoutError):
        return "the server did not answer in time (see request_timeout)"
    if isinstance(exc, socket.gaierror):
        return "the host name could not be resolved"
    if isinstance(exc, ConnectionRefusedError):
        return "the connection was refused"
    if isinstance(exc, (ConnectionError, http.client.IncompleteRead,
                        http.client.RemoteDisconnected)):
        return "the connection was closed before the response was complete"
    if isinstance(exc, http.client.HTTPException):
        return "the response was not valid HTTP"
    if isinstance(exc, OSError):
        return "a network error occurred (%s)" % type(exc).__name__
    return "an unexpected error occurred (%s)" % type(exc).__name__
