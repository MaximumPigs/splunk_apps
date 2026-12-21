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
the cut can never be shown in part.

Must remain valid on Python 3.9 as well as 3.13.
"""

import json
import re
import urllib.parse

import restcollector_accountscore as accountscore
import restcollector_auth_core as auth_core
import restcollector_collectorscore as collectorscore
import restcollector_core as core
import restcollector_validation as validation
from restcollector_statecore import RequestError, error_payload

MASK = auth_core.MASK
# The whole test, from the first secret read to the last request: Splunk Web gives up on a splunkd
# call after about 30 seconds, and a longer test would fail without a clear message.
TIME_LIMIT = 25
MAX_ITEMS = 3
MAX_PAGES = 2
MAX_RECORDS = 20
MAX_TEXT = 1024
MAX_EXCHANGES = 40
MAX_HEADERS_SHOWN = 50
MAX_MESSAGES = 20
MAX_EPOCH = 4102444800  # 2100-01-01: far enough, and small enough for every converter
ENDPOINT_KEYS = ("name", "settings", "earliest", "latest")

# The headers whose values are shown. Every other value is hidden, whatever the name.
ALLOWED_HEADERS = frozenset(("accept", "content-length", "content-type", "user-agent", "host"))
# A field (of a body, a query string or a sample record) whose name holds one of these, ignoring
# case and treating - as _, is hidden: a secret the account does not store is still a secret.
SENSITIVE_PARTS = ("password", "passwd", "secret", "token", "api_key", "apikey", "authorization")

HIDDEN_DEPTH = "(hidden: too deeply nested to be checked for secrets)"
FORBIDDEN = ("You can see the collectors but not test them: only the admin and sc_admin roles, or "
             "a role with the admin_all_objects capability, can test collectors.")
NO_SESSION = "Sign in to Splunk to test a collector."
LIMIT_NOTE = "The test stopped at its %d-second limit." % TIME_LIMIT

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

_SURROGATES = re.compile("[\ud800-\udfff]")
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
# ``<password>value</password>`` (any namespace prefix, any attributes) of an XML or HTML text.
_ELEMENT = re.compile(r'(?P<open><(?P<tag>[A-Za-z_][\w.:-]{0,199})(?:\s[^<>]{0,2000})?>)'
                      r'(?P<value>[^<]*)(?P<close></(?P=tag)\s*>)')
_FORM = re.compile(r"[^=&\s]+=[^&\s]*(?:&[^=&\s]+=[^&\s]*)*")


def sensitive(name):
    """True when a field's name says it holds a secret."""
    if not isinstance(name, str):
        return False
    text = name.lower().replace("-", "_")
    return any(part in text for part in SENSITIVE_PARTS)


def _clean(text):
    """No unpaired surrogate (JSON accepts ``"\\ud800"``; the answer must be encodable)."""
    return _SURROGATES.sub(core.REPLACEMENT, text)


def redact_text(text, redactor):
    """``text`` with every registered secret value replaced, whatever form it appears in."""
    return _clean(redactor.redact(text if isinstance(text, str) else str(text)))


def truncate(text):
    """``(text cut to MAX_TEXT characters, whether it was cut)``."""
    return (text[:MAX_TEXT], True) if len(text) > MAX_TEXT else (text, False)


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


def _mask_loose(text):
    """Text that is neither JSON nor a form: the value of every ``key: value`` / ``key=value`` pair
    and of every XML element whose name is sensitive replaced."""
    def element(match):
        local = match.group("tag").rpartition(":")[2]
        if not sensitive(local) or not match.group("value"):
            return match.group(0)
        return match.group("open") + MASK + match.group("close")

    def pair(match):
        key = match.group("dkey") or match.group("skey") or match.group("bkey")
        if not sensitive(key):
            return match.group(0)
        quote = match.group("value")[:1]
        return match.group("head") + (quote + MASK + quote if quote in ("\"", "'") else MASK)
    return _PAIR.sub(pair, _ELEMENT.sub(element, text))


def _mask_json(value):
    if isinstance(value, dict):
        return {key: MASK if sensitive(key) else _mask_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_json(item) for item in value]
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
                shown = json.dumps(_mask_json(parsed), ensure_ascii=False)
            except (ValueError, TypeError):
                shown = None
            if shown is not None:
                return redact_text(shown, redactor)
        # Not valid JSON (a template can build a near miss): the same rule on its text.
        return redact_text(_mask_loose(redact_text(text, redactor)), redactor)
    if "x-www-form-urlencoded" in (content_type or "").lower() or _FORM.fullmatch(text.strip()):
        return redact_text(_mask_pairs(redact_text(text, redactor)), redactor)
    return redact_text(_mask_loose(redact_text(text, redactor)), redactor)


def mask_text(text, redactor, content_type=""):
    """A request body or a sample record, ready to show (not yet cut): secrets replaced; the value
    of every JSON or form field with a sensitive name replaced. Text nested too deeply to be
    walked is not shown at all."""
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
    """The URL as sent, with the secrets replaced and the value of every sensitive query
    parameter replaced."""
    text = redact_text(url, redactor)
    base, mark, query = text.partition("?")
    if mark:
        query, hash_mark, fragment = query.partition("#")
        text = base + "?" + _mask_pairs(query) + hash_mark + fragment
    return redact_text(text, redactor)


def _printable(text, limit=100):
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in str(text))[:limit]


def mask_headers(pairs, allowed, redactor):
    """``(headers, cut)``: ``[{"name", "value"}]`` with every value hidden but the allowed
    headers' (and those still pass the secret replacement), at most ``MAX_HEADERS_SHOWN``; ``cut``
    is true when headers or characters were left out."""
    shown = []
    cut = len(pairs) > MAX_HEADERS_SHOWN
    for name, value in list(pairs)[:MAX_HEADERS_SHOWN]:
        name = redact_text(_printable(name), redactor)
        text = MASK
        if name.lower() in ALLOWED_HEADERS or name.lower() in allowed:
            text = redact_text(value if isinstance(value, str) else str(value), redactor)
            text, was_cut = truncate(text)
            cut = cut or was_cut
        shown.append({"name": name, "value": text})
    return shown, cut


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
    error = redact_text(exchange.error, redactor)[:MAX_TEXT] if exchange.error else None
    return {
        "stage": stage_of(exchange.setting),
        "setting": exchange.setting,
        "item": redact_text(exchange.item, redactor)[:MAX_TEXT] if exchange.item else None,
        "page": exchange.page,
        "retry": exchange.retry,
        "request": {"method": _printable(exchange.method, 16), "url": url, "headers": headers,
                    "body": body, "truncated": truncated},
        "response": response,
        "error": error,
    }


def _line(text, redactor):
    return truncate(redact_text(text, redactor))[0]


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
