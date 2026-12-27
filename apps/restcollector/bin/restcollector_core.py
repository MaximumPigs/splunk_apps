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

import errno
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
from collections import namedtuple

import restcollector_schema as schema
import restcollector_template_core as template

# ---------------------------------------------------------------- limits

# What the form and the input share (one definition: the collector settings schema).
MAX_URL_LENGTH = schema.max_length("collect_url")
MAX_BODY_LENGTH = schema.max_length("collect_body")
MAX_PAIRS = {"collect_params": 100, "collect_headers": 50, "auth_request_headers": 50,
             "discover_params": 100, "discover_headers": 50, "auth_request_params": 50,
             "refresh_grant_params": 50}
MAX_NAME_LENGTH = 256
MAX_VALUE_LENGTH = 8192
MAX_DATA_FIELD_LENGTH = schema.max_length("data_field")
# One year: far beyond any sensible poll, short of absurd values.
MAX_INTERVAL = schema.bounds("interval")[1]

DEFAULT_METHOD = schema.default("collect_method")
DEFAULT_TIMEOUT = int(schema.default("request_timeout"))
MIN_TIMEOUT, MAX_TIMEOUT = schema.bounds("request_timeout")
DEFAULT_INTERVAL = int(schema.default("interval"))

# The response is read into memory, so it is capped. Fixed rather than a
# setting: truncated JSON cannot be split into records, so a partial read has
# no safe meaning, and one more setting is one more thing to validate.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_RESPONSE_MIB = 16
MAX_REDIRECTS = 5
# The codes urllib follows. Any other 3xx (304 Not Modified, 300, 305) is an
# answer, not a redirect, and is reported as its status.
REDIRECT_CODES = (301, 302, 303, 307, 308)

METHODS = schema.choices("collect_method")
# TRACE and CONNECT are left out on purpose: neither collects data.
VERBS = schema.choices("collect_verb")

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

# The roots a ${...} can name. earliest, latest and secret always exist and
# token needs a type that has one (TOKEN_TYPES). With a discover type every
# other name is a field of the discovered item (see compile_template). The
# rest are part of the grammar but need a feature that is not built yet, and
# say so rather than being sent as empty text.
AVAILABLE_ROOTS = ("earliest", "latest")
# Names that always mean the built-in value: a discovered item's field of the
# same name never replaces one, or an API response could change which secret
# or token is sent.
RESERVED_ROOTS = ("earliest", "latest", "secret", "token", "state", "username", "password")
TOKEN_TYPES = ("login", "oauth", "google_service_account", "token")
AUTH_TYPES = ("none", "basic", "token", "login", "oauth", "google_service_account", "hmac")
# Text values, never objects: a field after them would always come out empty.
SCALAR_ROOTS = ("earliest", "latest", "token", "username", "password")
LATER_ROOTS = {
    "token": "uses ${token}, which needs an account with authentication = login, "
             "oauth, google_service_account or token (see the README's Accounts)",
    "secret": "uses ${secret:<name>}, which needs an account (see the README's Accounts)",
    "username": "uses ${username}, which is only available in login_body and auth_request_headers",
    "password": "uses ${password}, which is only available in login_body and auth_request_headers",
    "id": "uses ${id}, which needs discover_type (see the README's Discover)",
    "state": "uses ${state.<key>}, which needs state_tracking = true",
}


def roots_for(authentication, state=False, has_account=False):
    """The roots a collect template may use under the collector's account.
    ``has_account``: the collector names an account, whose secrets
    ``${secret:<name>}`` reads; ``authentication`` is that account's type
    (``token`` needs one that has a token). ``state`` (state_tracking is on)
    adds ``state``."""
    return (AVAILABLE_ROOTS + (("secret",) if has_account else ())
            + (("token",) if authentication in TOKEN_TYPES else ())
            + (("state",) if state else ()))

SETTING_NAMES = (
    "collect_url", "collect_method", "collect_verb", "collect_body",
    "collect_params", "collect_headers", "request_timeout", "data_field",
    "interval", "account",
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


# The response headers kept on a status error, for the one that matters
# (Retry-After). Bounded, and never logged.
MAX_ERROR_HEADERS = 100


class HTTPStatusError(Exception):
    """A non-2xx answer. ``setting`` (set when the request is sent) names the
    request in messages; ``headers`` is a tuple of (name, value). ``body`` is
    the start of the answer's body, kept only when the caller asked for it
    (``error_cap``): the token request's OAuth error code is read from it.
    Never logged and never part of a message."""

    def __init__(self, status, headers=(), body=b""):
        Exception.__init__(self, "HTTP %d" % status)
        self.status = status
        self.headers = tuple(headers)[:MAX_ERROR_HEADERS]
        self.body = body if isinstance(body, bytes) else b""
        self.setting = None


class ResponseTooLarge(Exception):
    pass


class ResponseTooSlow(TimeoutError):
    """A request that used up its whole time limit (connecting, redirects and the response
    together), whatever ``request_timeout`` is: so it is not described as one that waited too
    long for an answer."""

    def __init__(self, seconds):
        # An errno, as a socket timeout has: on Python 3.9 socket.SocketIO reads ``args[0]`` of
        # any OSError raised inside a read, and an empty ``args`` turned this into an IndexError.
        TimeoutError.__init__(self, errno.ETIMEDOUT, "the request's time limit was used up")
        self.seconds = seconds


class RedirectRefused(Exception):
    pass


# --------------------------------------------------------------- settings

# ``prefix`` names the settings in messages: discover's request is one of these
# too (``collect_url`` then holds discover_url), so a refusal names the setting
# the admin typed. ``item_fields`` lets ${name} be a discovered item's field.
Settings = namedtuple("Settings", [
    "collect_url", "method", "verb", "body", "params", "headers",
    "timeout", "data_field", "interval", "authentication", "prefix", "item_fields", "state",
    "has_account",
], defaults=("none", "collect", False, False, False))

PreparedRequest = namedtuple("PreparedRequest", ["method", "url", "headers", "body"])


_TRUE_WORDS = ("1", "true", "yes", "t", "on")
_FALSE_WORDS = ("0", "false", "no", "f", "off")


def parse_flag(raw, name, default):
    """A true/false setting, in the words every restcollector flag accepts."""
    text = _text(raw, name).lower()
    if not text:
        return default
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    raise SettingError(name, "must be true or false (1, 0, true, false, yes, no, t, f, on or off)")


def _text(raw, name):
    """The stripped text of a setting; a missing or blank one is ''."""
    value = raw.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SettingError(name, "must be text")
    return value.strip()


# An account's name is a stanza in restcollector_accounts.conf, part of a
# storage/passwords realm and a path segment of the REST endpoint, so it is
# limited to what needs no escaping in any of them.
ACCOUNT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
ACCOUNT_NAME_RULE = "must be 1 to 64 letters, digits, _ or -, starting with a letter or digit"
# splunkd keeps the stanza of that name for conf defaults.
RESERVED_ACCOUNT_NAME = "default"


def check_account_name(name, setting="account"):
    """The name, or ``SettingError`` naming ``setting`` and never the value."""
    if not isinstance(name, str) or not ACCOUNT_NAME.match(name):
        raise SettingError(setting, ACCOUNT_NAME_RULE)
    if name.lower() == RESERVED_ACCOUNT_NAME:
        raise SettingError(setting, "cannot be named default; choose another name")
    return name


def parse_account_setting(raw):
    """The collector's ``account``: the name, or '' for no authentication."""
    name = _text(raw, "account")
    return check_account_name(name) if name else ""


_HOST_NAME = re.compile(r"[a-z0-9._-]+")
_IPV6_HOST = re.compile(r"[0-9a-f:.]+")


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
    # urlsplit takes anything up to / ? or # as the host, so https://a${b}/
    # (a literal $${ in the URL) or https://a{b}/ would pass and only fail
    # at run time as a name that does not resolve.
    if not (_HOST_NAME.fullmatch(host) or (":" in host and _IPV6_HOST.fullmatch(host))):
        raise SettingError(setting, "must name a valid host name: letters, digits, dots, "
                                    "hyphens and underscores, or an [IPv6] address")
    if "@" in parts.netloc:
        raise SettingError(setting, "must not contain a user name or password; "
                                    "credentials are not accepted in the URL")
    if "#" in url:
        raise SettingError(setting, "must not contain a #fragment")
    return url


UNPAIRED = "must not contain an unpaired surrogate (a character that cannot be encoded)"


def has_surrogate(text):
    """Half a surrogate pair: JSON and settings can hold one, and UTF-8 has no bytes for it."""
    return any("\ud800" <= char <= "\udfff" for char in text)


def _check_text_chars(setting, text, what):
    if has_surrogate(text):
        raise SettingError(setting, "%s %s" % (what, UNPAIRED))
    for char in text:
        if char in "\r\n\x00":
            raise SettingError(setting, "%s must not contain a line break or NUL character" % what)


SIGN_IN_NO_STATE = ("uses ${state.<key>}, which the sign-in settings cannot use: they run once "
                    "per run, before any collect request")


def compile_template(text, setting, where="", roots=AVAILABLE_ROOTS, item_fields=False,
                     no_state=None, reasons=None):
    """Parse one setting's text; raise ``SettingError`` naming the setting,
    the entry (``where``), the 1-based position and a fixed reason.

    Every root is checked here, not in the parser, so a later feature adds its
    own without touching it. With ``item_fields`` a name that is not a root is a
    field of the discovered item; the reserved names keep their meaning.
    ``reasons`` replaces the reason ``LATER_ROOTS`` gives for a root, for a setting
    where that advice would be wrong (it tells a sign-in request to use a token type).
    """
    prefix = where + ": " if where else ""
    try:
        parsed = template.parse_template(text)
    except template.TemplateError as exc:
        raise SettingError(setting, "%sposition %d: %s" % (prefix, exc.position, exc.reason))
    for root, position in parsed.root_uses:
        if root in roots:
            continue
        if item_fields and root not in RESERVED_ROOTS:
            continue
        reason = (no_state if root == "state" and no_state
                  else (reasons or {}).get(root) or LATER_ROOTS.get(root))
        if reason is None:
            reason = ("unknown placeholder; the placeholders are %s" % ", ".join(roots))
        raise SettingError(setting, "%sposition %d: %s" % (prefix, position, reason))
    if "state" in roots:
        with_fields = {position for root, position in parsed.field_uses if root == "state"}
        for root, position in parsed.root_uses:
            if root == "state" and position not in with_fields:
                raise SettingError(setting, "%sposition %d: uses ${state} without a key; write "
                                            "${state.<key>}" % (prefix, position))
        for root, position in parsed.deep_uses:
            if root == "state":
                raise SettingError(setting, "%sposition %d: a saved state value has no fields; use "
                                            "${state.<key>}" % (prefix, position))
    # earliest and latest are numbers: a field after them would always come
    # out empty, which drops the parameter without a word.
    for root, position in parsed.field_uses:
        if root in SCALAR_ROOTS:
            what = ("earliest and latest are numbers" if root in ("earliest", "latest")
                    else "${%s} is a single value" % root)
            raise SettingError(setting, "%sposition %d: %s and have no fields; remove the part "
                                        "after the dot" % (prefix, position, what))
    return parsed


def render_template(parsed, context, setting, where=""):
    """Render at run time; a failure (a time filter on a value that is not a
    time) is a ``SettingError`` with the position, never the value."""
    try:
        return parsed.render(context)
    except template.TemplateError as exc:
        prefix = where + ": " if where else ""
        raise SettingError(setting, "%sposition %d: %s" % (prefix, exc.position, exc.reason))


def check_url_template(url, setting="collect_url", roots=AVAILABLE_ROOTS, item_fields=False):
    """The save-time URL check for a URL that holds placeholders.

    The shape is checked with each placeholder as ``x``, and the literal text
    before the first one must hold the whole ``https://host[:port]`` and the
    ``/`` or ``?`` that ends it. A placeholder can then never supply the
    scheme or any part of the host or port: once a value can come from a
    response (``${id}``, ``${state.x}``), ``https://a${id}`` would let the API
    choose where the next request goes.
    """
    if len(url) > MAX_URL_LENGTH:
        raise SettingError(setting, "must be at most %d characters" % MAX_URL_LENGTH)
    parsed = compile_template(url, setting, roots=roots, item_fields=item_fields)
    if parsed.has_placeholders and not _URL_AUTHORITY.match(parsed.literal_prefix()):
        raise SettingError(setting, "must spell out https://, the host name and any port, followed "
                                    "by / or ?, before the first placeholder; a placeholder cannot "
                                    "supply any of them")
    check_https_url(parsed.with_placeholders_as("x"), setting)
    return parsed


# https:// and an authority that a following / or ? ends, as urlsplit reads it.
_URL_AUTHORITY = re.compile(r"https://([^/?#]+)[/?]", re.I)


def _url_authority(url):
    match = _URL_AUTHORITY.match(url)
    return match.group(1).lower() if match else None


HEADER_SETTINGS = ("collect_headers", "auth_request_headers", "discover_headers")


def parse_pairs(raw_text, setting, roots=AVAILABLE_ROOTS, item_fields=False, reasons=None):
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
    headers = setting in HEADER_SETTINGS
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
            # A credential header is accepted only when its value is a
            # ${secret:...}, so no credential is typed into a plain input.
            if name.lower() in REFUSED_HEADERS and not (
                    name.lower() == "authorization" and "secret" in compile_template(
                        value, setting, "%s: the value" % where, roots, item_fields,
                        reasons=reasons).roots):
                raise SettingError(
                    setting, "%s: this header is not accepted (credentials do not belong in "
                    "a plain input: Authorization is accepted only with a ${secret:<name>} in its "
                    "value, and Proxy-Authorization and Cookie are refused; Host, "
                    "Content-Length, Transfer-Encoding and Connection are set by the "
                    "request itself)" % where)
            if name.lower() in seen:
                raise SettingError(setting, "%s: this header is listed twice" % where)
            seen.add(name.lower())
            if any(ord(c) > 126 or (ord(c) < 32 and c != "\t") for c in value):
                raise SettingError(setting, "%s: the value must use printable ASCII characters" % where)
        # Header names stay literal (the name check above refuses "{"); a
        # parameter name may hold placeholders.
        if not headers:
            compile_template(name, setting, "%s: the name" % where, roots, item_fields,
                             reasons=reasons)
        compile_template(value, setting, "%s: the value" % where, roots, item_fields,
                         reasons=reasons)
        pairs.append((name, value))
    return pairs


MAX_SAFE_HEADERS = 50


def parse_safe_headers(raw):
    """The header names (lower case) the collector's ``safe_headers`` setting adds to the ones a
    test run shows: a comma-separated list of header names. Blank is none. Raises
    ``SettingError``. A real run does not use it; it is checked so a bad list is refused when the
    collector is saved."""
    if raw is None or not str(raw).strip():
        return frozenset()
    if len(str(raw)) > schema.max_length("safe_headers"):
        raise SettingError("safe_headers", "must be at most %d characters" % schema.max_length("safe_headers"))
    names = [part.strip() for part in str(raw).split(",")]
    if len(names) > MAX_SAFE_HEADERS:
        raise SettingError("safe_headers", "must name at most %d headers" % MAX_SAFE_HEADERS)
    for name in names:
        if not name or not HEADER_NAME.match(name):
            raise SettingError("safe_headers", "must be header names separated by commas, "
                                                    "for example X-Request-Id, Retry-After")
    return frozenset(name.lower() for name in names)


def parse_data_field(raw, name):
    """The dotted path in ``raw[name]`` (``data_field`` or ``discover_data_field``)."""
    data_field = _text(raw, name)
    if len(data_field) > MAX_DATA_FIELD_LENGTH:
        raise SettingError(name, "must be at most %d characters" % MAX_DATA_FIELD_LENGTH)
    if data_field:
        if any(ord(c) < 32 or ord(c) == 127 for c in data_field):
            raise SettingError(name, "must not contain control characters")
        if any(not segment for segment in data_field.split(".")):
            raise SettingError(name, "must be a dotted path such as data.items "
                                     "with no empty part; leave it blank when the body "
                                     "itself holds the records")
    return data_field


def parse_settings(raw, item_fields=False, prefix="collect", authentication="none",
                   has_account=False):
    """Validate every setting of one collector and return ``Settings``.

    ``raw`` maps setting names to the text Splunk holds. Raises
    ``SettingError`` naming the first setting that is wrong.

    ``item_fields``: a discover type is set, so ${name} may be a field of the
    discovered item. ``prefix="discover"`` reads the discover request's own
    copy of each request setting (``discover_url``, ``discover_method``, ...);
    the timeout and interval are the collector's.

    ``authentication`` and ``has_account`` describe the collector's account (the
    type of the account it names, and whether it names one): which of
    ``${token}`` and ``${secret:<name>}`` a template may use depends on them.
    The collector's own settings never hold a credential setting.
    """
    if authentication not in AUTH_TYPES:
        raise SettingError("account", "has an unknown authentication type")
    state = prefix == "collect" and parse_flag(raw, "state_tracking", False)
    roots = roots_for(authentication, state, has_account)
    url_name, method_name, verb_name = prefix + "_url", prefix + "_method", prefix + "_verb"
    body_name, params_name, headers_name = prefix + "_body", prefix + "_params", prefix + "_headers"

    url = _text(raw, url_name)
    check_url_template(url, url_name, roots, item_fields)

    method = _text(raw, method_name).lower() or DEFAULT_METHOD
    if method not in METHODS:
        raise SettingError(method_name, "must be one of %s" % ", ".join(METHODS))

    verb = _text(raw, verb_name).upper()
    if method == "other":
        if not verb:
            raise SettingError(verb_name, "is required when %s is other; "
                                          "use one of %s" % (method_name, ", ".join(VERBS)))
        if verb not in VERBS:
            raise SettingError(verb_name, "must be one of %s" % ", ".join(VERBS))
    else:
        # Left over from a form switched away from "other": harmless, so ignored.
        verb = ""

    body = raw.get(body_name)
    if body is None:
        body = ""
    if not isinstance(body, str):
        raise SettingError(body_name, "must be text")
    if len(body) > MAX_BODY_LENGTH:
        raise SettingError(body_name, "must be at most %d characters" % MAX_BODY_LENGTH)
    if "\x00" in body:
        raise SettingError(body_name, "must not contain a NUL character")
    # A lone surrogate passes every check above and then cannot be sent: UTF-8 has no bytes for it.
    if has_surrogate(body):
        raise SettingError(body_name, UNPAIRED)
    compile_template(body, body_name, roots=roots, item_fields=item_fields)

    params = parse_pairs(_text(raw, params_name), params_name, roots, item_fields)
    headers = parse_pairs(_text(raw, headers_name), headers_name, roots, item_fields)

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

    data_field = parse_data_field(raw, "data_field" if prefix == "collect" else prefix + "_data_field")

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

    settings = Settings(url, method, verb, body, params, headers, timeout, data_field, interval,
                        authentication, prefix, item_fields, state, has_account)
    # Last, so every shape error above keeps its own message and this only
    # catches what parses but can never be sent.
    check_with_samples(settings)
    return settings


# ----------------------------------------------------------- sample check

# Any real time range works; these are only to make time filters render.
SAMPLE_EARLIEST = 1700000000
SAMPLE_LATEST = 1700003600
# Every value known only at run time (a secret, the token, a saved value, a
# discovered item's field) is sampled as this. It is valid in every filter
# (epoch seconds, a time, text) and in every position of a URL, so a template
# that fails with it fails with any value.
SAMPLE_VALUE = "1"


class _SampleFields(dict):
    """An object that has every field, each holding ``SAMPLE_VALUE``."""

    def get(self, key, default=None):
        return SAMPLE_VALUE


def _sample_roots(settings):
    """``{root: whole value (True) or object with fields (False)}`` for the
    names the request's templates use that only a run supplies, or ``None``
    when the sample cannot follow them (a path two levels deep, or a name used
    both whole and by field), because an empty value in a time filter would
    then refuse a template the real item serves."""
    texts = [settings.collect_url]
    for name, value in settings.params:
        texts.extend((name, value))
    texts.extend(value for _, value in settings.headers)
    if settings.method in ("post_with_body", "other"):
        texts.append(settings.body)
    found = {}
    for text in texts:
        try:
            parsed = template.parse_template(text)
        except template.TemplateError:
            return None
        if any(root not in RESERVED_ROOTS for root, _ in parsed.deep_uses):
            return None
        # Per use, not per text: ``${id}${id.x}`` in one text is a name used
        # both whole and by field, which the sample cannot serve.
        fielded = set(parsed.field_uses)
        for use in parsed.root_uses:
            root = use[0]
            if root in RESERVED_ROOTS:
                continue
            whole = use not in fielded
            if found.setdefault(root, whole) != whole:
                return None
    return found


def check_with_samples(settings):
    """Build the request once with sample values, so a template that parses
    but can only fail at run time (a time filter on text, a placeholder that
    puts a space or ``#`` into the URL) is refused when the collector is saved,
    with the message the run would have logged. Raises ``SettingError``."""
    shapes = _sample_roots(settings)
    if shapes is None:
        return
    item = {root: SAMPLE_VALUE if whole else _SampleFields() for root, whole in shapes.items()}
    build_request(settings, SAMPLE_EARLIEST, SAMPLE_LATEST,
                  extra_context={"secret": lambda name: SAMPLE_VALUE, "token": SAMPLE_VALUE},
                  item=item, state=_SampleFields())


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


# ---------------------------------------------------------------- request

def _header_value(text, where, setting="collect_headers"):
    """A rendered header value must still be something a header can carry: a
    value that came from a response could hold a line break."""
    text = text.strip()
    if len(text) > MAX_VALUE_LENGTH:
        raise SettingError(setting, "%s: the value after replacement is longer than %d "
                           "characters" % (where, MAX_VALUE_LENGTH))
    if any(ord(c) > 126 or (ord(c) < 32 and c != "\t") for c in text):
        raise SettingError(setting, "%s: the value after replacement holds a character "
                           "a header cannot carry" % where)
    return text


def _drop_query_names(query, names):
    """``query`` without the parameters called ``names``, the others exactly
    as they were written (no re-encoding)."""
    kept = [piece for piece in query.split("&")
            if piece and urllib.parse.unquote_plus(piece.split("=", 1)[0]) not in names]
    return "&".join(kept)


def build_request(settings, earliest, latest, page=None, extra_context=None, item=None, state=None):
    """The request one run sends, with every ``${...}`` rendered.

    A parameter whose name already appears in the URL's own query is dropped,
    so the URL's value wins. A parameter or header whose value holds a
    placeholder and comes out empty is not sent; a literal empty value is.

    ``page`` (from restcollector_paginationcore) changes one page's request.
    Its ``params`` are paging parameters: they replace same-named ones in the
    URL's query and in collect_params (the URL does not win here, or page 2
    would resend the URL's first-page value) and go wherever collect_params go.
    Its ``url`` is a next-page URL, used as given; the method, headers and
    body stay those of the first request.

    ``state`` is the saved state (``${state.<key>}``); empty on a first run.

    ``item`` holds the fields of the discovered item. They go into the context
    first, so earliest, latest and what authentication supplies (``token``,
    ``secret``) always win over an item field of the same name.
    """
    context = dict(item or {})
    context.update({"earliest": earliest, "latest": latest})
    context.update(extra_context or {})
    # After the item's fields: the name is reserved, so an item cannot replace it.
    context["state"] = state if isinstance(state, _SampleFields) else dict(state or {})
    roots = roots_for(settings.authentication, settings.state, settings.has_account)
    fields = settings.item_fields
    url_name = settings.prefix + "_url"
    params_name = settings.prefix + "_params"
    headers_name = settings.prefix + "_headers"
    body_name = settings.prefix + "_body"
    url_template = compile_template(settings.collect_url, url_name, roots=roots, item_fields=fields)
    url = render_template(url_template, context, url_name)
    # Checked again after rendering; nothing may turn the URL into a
    # non-https one, or send it to another host than the one typed.
    check_https_url(url, url_name)
    if url_template.has_placeholders and (
            _url_authority(url) != _url_authority(url_template.literal_prefix())):
        raise SettingError(url_name, "the host name or port changed when the placeholders "
                                          "were replaced; type them out before the first placeholder")
    parts = urllib.parse.urlsplit(url)
    page_params = list(page.params) if page is not None and page.params else []
    page_names = {name for name, _ in page_params}
    if page_names:
        parts = parts._replace(query=_drop_query_names(parts.query, page_names))
        url = urllib.parse.urlunsplit(parts)
    url_names = {name for name, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)}
    params = []
    for number, (name, value) in enumerate(settings.params, 1):
        where = "entry %d" % number
        name_template = compile_template(name, params_name, where + ": the name", roots, fields)
        value_template = compile_template(value, params_name, where + ": the value", roots, fields)
        name = render_template(name_template, context, params_name, where + ": the name")
        if not name or name in url_names:
            continue
        value = render_template(value_template, context, params_name, where + ": the value")
        if len(name) > MAX_NAME_LENGTH or len(value) > MAX_VALUE_LENGTH:
            raise SettingError(params_name, "%s: the name or value after replacement is too "
                               "long (at most %d and %d characters)"
                               % (where, MAX_NAME_LENGTH, MAX_VALUE_LENGTH))
        if value == "" and value_template.has_placeholders:
            continue
        params.append((name, value))
    params = [pair for pair in params if pair[0] not in page_names] + page_params

    headers = []
    for number, (name, value) in enumerate(settings.headers, 1):
        where = "entry %d" % number
        value_template = compile_template(value, headers_name, where + ": the value", roots, fields)
        text = _header_value(render_template(value_template, context, headers_name,
                                             where + ": the value"), where, headers_name)
        if text == "" and value_template.has_placeholders:
            continue
        headers.append((name, text))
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
            text = render_template(compile_template(settings.body, body_name, roots=roots,
                                                    item_fields=fields), context, body_name)
            if len(text) > MAX_BODY_LENGTH:
                raise SettingError(body_name, "must be at most %d characters after "
                                   "replacement" % MAX_BODY_LENGTH)
            body = text.encode("utf-8")
            default_type = ("application/json" if text.lstrip()[:1] in ("{", "[")
                            else "text/plain; charset=utf-8")
    if body is not None and "content-type" not in present:
        headers.append(("Content-Type", default_type))
    if "user-agent" not in present:
        headers.append(("User-Agent", USER_AGENT))
    if "accept" not in present:
        headers.append(("Accept", DEFAULT_ACCEPT))
    if page is not None and page.url:
        url = check_https_url(page.url, url_name)
    return PreparedRequest(method, url, headers, body)


# ---------------------------------------------------------------- response

def _charset(content_type):
    match = re.search(r"charset\s*=\s*\"?([A-Za-z0-9_.:-]+)", content_type or "", re.I)
    return match.group(1) if match else "utf-8"


def clean_text(text):
    """Replace what XML cannot carry (see XML_UNSAFE)."""
    return XML_UNSAFE.sub(REPLACEMENT, text)


def _walk(value, path, setting="data_field"):
    """The value at a dotted ``path``; a number picks a list element."""
    for segment in path.split("."):
        if isinstance(value, dict) and segment in value:
            value = value[segment]
        elif isinstance(value, list) and segment.isascii() and segment.isdigit() and int(segment) < len(value):
            value = value[int(segment)]
        else:
            raise ResponseError("%s was not found in the response; check the "
                                "setting against the response's structure" % setting)
    return value


Parsed = namedtuple("Parsed", ["data", "is_json", "text"])


def decode_body(body, content_type):
    """The body as text, in the character set the Content-Type names (UTF-8
    when it names none)."""
    charset = _charset(content_type)
    if charset.lower().replace("_", "-") in ("utf-8", "utf8"):
        charset = "utf-8-sig"
    try:
        return body.decode(charset)
    except LookupError:
        raise ResponseError("the response declares a character set that is not known")
    except UnicodeError:  # not only UnicodeDecodeError: idna, punycode and undefined raise the base class
        raise ResponseError("the response is not valid text in its character set (%s)"
                            % ("UTF-8" if charset == "utf-8-sig" else "the declared one"))


def parse_body(body, content_type):
    """Decode and parse a response body once. ``Parsed.data`` is the JSON
    value (``is_json``); for anything else ``text`` is the decoded body."""
    text = decode_body(body, content_type)
    try:
        return Parsed(json.loads(text), True, None)
    except (ValueError, RecursionError):
        return Parsed(None, False, text)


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
    return iter_records_from(parse_body(body, content_type), data_field)


def iter_records_from(parsed, data_field, add=None, observe=None):
    """``iter_records`` for a body ``parse_body`` has already read, so a
    paging run decodes and parses each page once.

    ``add(record)`` returns the record to write (discover adds the item's
    fields to a JSON object); it must not change its argument.

    ``observe(record)`` sees each record (the object that is indexed; ``None``
    for a response that is not JSON) just before it is serialised, for saved
    state.
    """
    if not parsed.is_json:
        raw = parsed.text.strip()
        if raw and observe is not None:
            observe(None)
        return iter([clean_text(raw)] if raw else [])
    data = parsed.data
    if data_field:
        data = _walk(data, data_field)
    if data is None:
        return iter([])
    records = data if isinstance(data, list) else [data]
    if add is not None:
        records = (add(record) for record in records)
    if observe is not None:
        records = _observed(records, observe)
    return (clean_text(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            for record in records)


def _observed(records, observe):
    for record in records:
        observe(record)
        yield record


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


# The record each run leaves next to the time-range checkpoint, for the Inputs
# page (last run and last result). One definition for the input that writes it
# and the endpoint that reads it. Small by design: it is read from disk for every
# row of the list.
LAST_RUN_SUFFIX = ".last_run.json"
MAX_LAST_RUN_BYTES = 4096
MAX_LAST_RUN_MESSAGE = 1024
MAX_LAST_RUN_COUNT = 10 ** 12


def status_name(stanza):
    """The last-run record's file name for a stanza: the checkpoint's hash, so
    no stanza text becomes a path."""
    return checkpoint_name(stanza)[:-len(".json")] + LAST_RUN_SUFFIX


def _count_or_none(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_LAST_RUN_COUNT:
        raise ValueError("count")
    return value


def encode_last_run(finished, ok, records=None, pages=None, message=""):
    """The record's text. ``message`` is cut to the cap; the caller passes text
    that already went through the redactor."""
    text = message if isinstance(message, str) else ""
    # A lone surrogate cannot be written as UTF-8; the record would be lost.
    text = text.encode("utf-8", "replace").decode("utf-8")
    # A control character (a NUL above all, which decode_last_run refuses) becomes a space: the
    # message is one line on the page.
    text = "".join(" " if ord(c) < 32 or 127 <= ord(c) < 160 or c in "\u2028\u2029" else c
                   for c in text)[:MAX_LAST_RUN_MESSAGE]
    # ensure_ascii=False: escaped, a message of non-ASCII text (an API's error in another
    # language) is six characters a letter and the record outgrows MAX_LAST_RUN_BYTES, which the
    # reader then refuses ("Not run yet"). Unescaped, the message is at most two characters a
    # letter (a quote or a backslash), well inside the cap.
    return json.dumps({"version": 1, "finished": int(finished), "ok": bool(ok),
                       "records": _count_or_none(records), "pages": _count_or_none(pages),
                       "message": text}, ensure_ascii=False)


def decode_last_run(text):
    """``{"finished", "ok", "records", "pages", "message"}`` from a record, or
    None for anything unreadable or out of range (a hand-edited file, a half
    write). Never raises."""
    if not isinstance(text, str) or len(text) > MAX_LAST_RUN_BYTES:
        return None
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            return None
        finished, ok, message = data.get("finished"), data.get("ok"), data.get("message", "")
        if isinstance(finished, bool) or not isinstance(finished, (int, float)):
            return None
        if finished != finished or not 0 <= finished < 10 ** 11:
            return None
        if not isinstance(ok, bool) or not isinstance(message, str):
            return None
        if len(message) > MAX_LAST_RUN_MESSAGE or "\x00" in message:
            return None
        message.encode("utf-8")
        return {"finished": int(finished), "ok": ok, "records": _count_or_none(data.get("records")),
                "pages": _count_or_none(data.get("pages")), "message": message}
    except (ValueError, TypeError, RecursionError, OverflowError):
        return None


# The marker a run leaves while it is going (only with saved state on), so the state endpoint can
# refuse a change a run would overwrite when it ends. A file, because each run is its own process.
RUNNING_SUFFIX = ".running.json"
MAX_RUNNING_BYTES = 256
RUNNING_SLACK_SECONDS = 60
# The furthest ahead of the time it is read that a marker may say a run will still be going: the
# 3600-second ceiling of the run's time limit and of its paging time limit, one whole response
# after it (restcollector_http.MAX_TOTAL_SECONDS) and the slack, with a minute to spare. A run that
# outlasts its first ``until`` renews the marker, moving ``until`` (never ``started``) to the whole
# limit of the request it is about to send, plus three request timeouts (at most 3 x 300 s) or the
# slack when longer, so counted from the read it stays well inside this. A marker that says
# more is a broken one, never a run.
MAX_RUNNING_SPAN = 3600 + 600 + 120


def running_name(stanza):
    """The run marker's file name for a stanza: the checkpoint's hash, so no stanza
    text becomes a path."""
    return checkpoint_name(stanza)[:-len(".json")] + RUNNING_SUFFIX


def encode_running(started, until, pid):
    """The marker's text: three numbers and nothing a person typed."""
    return json.dumps({"started": int(started), "until": int(until), "pid": int(pid)})


def decode_running(text, now, alive=None):
    """True when ``text`` is the marker of a run that is still going at ``now``.

    Anything unreadable, out of range, expired or whose process is gone
    (``alive(pid)`` is False) is "not running": a broken or stale marker must
    never keep a collector's state locked for good. Never raises.

    A run that goes on longer than its first ``until`` renews the marker (a later ``until``, the
    same ``started``), so the span is checked from ``now``, not from ``started``: a broken marker
    still locks a collector for at most ``MAX_RUNNING_SPAN`` past any read.
    """
    if not isinstance(text, str) or len(text) > MAX_RUNNING_BYTES:
        return False
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            return False
        started, until, pid = data.get("started"), data.get("until"), data.get("pid")
        for number in (started, until, pid):
            if isinstance(number, bool) or not isinstance(number, int):
                return False
        if isinstance(now, bool) or not isinstance(now, (int, float)) or now != now:
            return False
        if not 0 < started < 10 ** 11 or not 0 < until < 10 ** 11 or pid < 1 or pid > 2 ** 31:
            return False
        if until < started or until - now > MAX_RUNNING_SPAN:
            return False
        if not started - RUNNING_SLACK_SECONDS <= now < until:
            return False
        return alive(pid) is not False if alive is not None else True
    except (ValueError, TypeError, RecursionError, OverflowError):
        return False


def modinput_directory():
    """Where the input keeps its checkpoints, last-run records and run markers."""
    return os.path.join(os.environ.get("SPLUNK_HOME", ""), "var", "lib", "splunk", "modinputs",
                        "restcollector")


def display_name(stanza):
    """The collector name for a log line: the part after ``restcollector://``,
    with anything unprintable replaced."""
    name = stanza.split("://", 1)[-1]
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in name)[:100]


# ------------------------------------------------------------ error text

def _own_attr(exc, name):
    """``getattr(exc, name, None)`` that also survives an ``HTTPError`` built
    without a body: on Python 3.9 its ``__getattr__`` raises ``KeyError``, not
    ``AttributeError``, for a name it does not have."""
    try:
        return getattr(exc, name, None)
    except (AttributeError, KeyError):
        return None


def retry_suffix(exc):
    """``"; <what retrying did>"`` for a failure that was retried or refused a
    retry, else an empty string."""
    note = _own_attr(exc, "retry_note")
    return "; %s" % note if isinstance(note, str) and note else ""


def describe_error(exc):
    """Fixed text for a failure, naming what to check, and what retrying did.
    Never ``str(exc)``: a certificate error holds the host name and an HTTP
    error can hold a URL."""
    return _describe(exc) + retry_suffix(exc)


def _describe(exc):
    # An authentication or secret-store failure carries its own fixed text.
    safe_text = _own_attr(exc, "safe_text")
    if isinstance(safe_text, str):
        return safe_text
    if isinstance(exc, (SettingError, template.TemplateError)):
        return str(exc)
    if isinstance(exc, ResponseError):
        return str(exc)
    if isinstance(exc, HTTPStatusError):
        # Named by its setting, not its URL: a path can hold an account id or token.
        where = " to the %s request" % exc.setting if exc.setting else ""
        return "the server answered HTTP %d%s" % (exc.status, where)
    if isinstance(exc, ResponseTooLarge):
        return ("the response is larger than the %d MiB limit; nothing was indexed"
                % MAX_RESPONSE_MIB)
    if isinstance(exc, ResponseTooSlow):
        return ("the server did not send its whole response within %d seconds, the limit for one "
                "request and its redirects" % exc.seconds)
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
    if isinstance(exc, UnicodeEncodeError):
        # The last resort: each value is meant to be refused by name where it enters. Fixed text:
        # the exception holds the value, which can be a secret.
        return ("a setting, a stored secret or a value from the API holds a character that cannot "
                "be sent, such as an unpaired surrogate (a JSON \\ud800 with no partner); look for "
                "it in the collector's and the account's settings and secrets, and in the API's "
                "answer")
    if isinstance(exc, OSError):
        return "a network error occurred (%s)" % type(exc).__name__
    return "an unexpected error occurred (%s)" % type(exc).__name__
