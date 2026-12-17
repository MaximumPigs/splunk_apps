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

"""The REST endpoint behind the Inputs page: list collectors, enable, disable,
delete and clone one.

No splunklib import, so it is unit tested without Splunk. The calls to splunkd
are in restcollector_collectors (the SDK adapter, the ``gateway`` here), the
last-run records are read through ``statuses`` (a small object over the
modular input's checkpoint directory), and the endpoint's script is
restcollector_collectors_rest.

A row is built from an allow-list of a collector's settings, so nothing else
(a URL's path or query, which can hold an API key, a header, a body, a state
expression) can reach a response.

Must remain valid on Python 3.9 as well as 3.13.
"""

import re

import restcollector_accountscore as accountscore
import restcollector_core as core
import restcollector_statecore as statecore
from restcollector_statecore import RequestError, error_payload

MAX_REQUEST_BYTES = 64 * 1024
MAX_NAME_LENGTH = 1024
CLONE_SUFFIX = "-CLONE"
ACTIONS = ("enable", "disable", "delete", "clone")
BODY_KEYS = ("action", "name")
FORBIDDEN = ("You can see the collectors but not change them: only the admin and sc_admin "
             "roles, or a role with the admin_all_objects capability, can add, "
             "change or delete collectors.")
NO_SESSION = "Sign in to Splunk to see or change collectors."

# What a clone carries over: every setting the input's scheme declares and the
# input's own four. Never ``disabled`` (a clone is created disabled), ``eai:*``
# or ``python.*`` (splunkd's own keys). tests/test_restcollector_collectorscore.py
# asserts this equals the scheme's argument names, so a setting added to the
# input cannot be left out of a clone.
SCHEME_SETTINGS = (
    "collect_url", "collect_method", "collect_verb", "collect_body", "collect_params",
    "collect_headers", "account", "request_timeout", "data_field", "pagination_type",
    "response_attribute", "next_parameter", "page_limit", "last_page_expression", "next_relation",
    "current_relation", "offset_field", "starting_offset", "limit_field", "record_limit",
    "total_record_field", "page_field", "starting_page", "size_field", "total_page_field",
    "zero_based_index", "stop_on_empty_results", "retry_type", "retry_interval_ms", "retry_limit",
    "retry_multiplier", "retry_max_interval_ms", "retry_codes", "honor_retry_after",
    "retry_after_header", "retry_connection_timeout", "retry_connection_reset", "state_tracking",
    "state_update_expression", "state_merge_expression", "discover_type", "discover_items",
    "discover_result", "discover_data_field", "discover_item_field", "discover_url",
    "discover_method", "discover_verb", "discover_body", "discover_params", "discover_headers",
    "discover_response_format", "remove_discover_fields", "discover_pagination_type",
    "discover_response_attribute", "discover_next_parameter", "discover_page_limit",
    "discover_last_page_expression", "discover_next_relation", "discover_current_relation",
    "discover_offset_field", "discover_starting_offset", "discover_limit_field",
    "discover_record_limit", "discover_total_record_field", "discover_page_field",
    "discover_starting_page", "discover_size_field", "discover_total_page_field",
    "discover_zero_based_index", "discover_stop_on_empty_results")
COMMON_SETTINGS = ("interval", "index", "sourcetype", "host", "source")
CLONE_KEYS = SCHEME_SETTINGS + COMMON_SETTINGS


class CollectorStoreError(Exception):
    """A call to splunkd failed. Only the HTTP status is kept (0: none): the
    SDK's text can hold the request path."""

    def __init__(self, status):
        Exception.__init__(self, "HTTP %d" % status if status else "failed")
        self.status = status


# ------------------------------------------------------------------ input

def check_name(name):
    """The collector's name from a request, or a 400 that never repeats it."""
    if not isinstance(name, str) or not name.strip():
        raise RequestError(400, "name must be the collector's name, as text.")
    if len(name) > MAX_NAME_LENGTH - len(CLONE_SUFFIX):
        raise RequestError(400, "name must be at most %d characters." % (MAX_NAME_LENGTH - len(CLONE_SUFFIX)))
    if accountscore._unstorable(name):
        raise RequestError(400, "name holds a character that cannot be stored (a NUL or an "
                                "unpaired surrogate); remove it.")
    # C0, DEL, C1 and the line and paragraph separators: none can be typed into a name, and each
    # would split or hide an audit line.
    if any(ord(c) < 32 or 127 <= ord(c) < 160 or c in "\u2028\u2029" for c in name):
        raise RequestError(400, "name holds a control character; a collector's name has none.")
    return name


def parse_request(body):
    """``(action, name)`` from a POST body, or ``RequestError``."""
    data = accountscore.parse_body(body, MAX_REQUEST_BYTES)
    for key in data:
        if not isinstance(key, str) or key not in BODY_KEYS:
            # The key is the caller's own text: print only what is safe to show.
            shown = key if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key) else "A key"
            raise RequestError(400, "%s is not accepted: send only action and name." % shown)
    action = data.get("action")
    if action not in ACTIONS:
        raise RequestError(400, "action must be enable, disable, delete or clone.")
    return action, check_name(data.get("name"))


# ----------------------------------------------------------------- output

_AUTHORITY = re.compile(r"https://([^/?#\s]+)", re.I)
_HOST = re.compile(r"[a-z0-9._:\[\]-]{1,255}\Z")
_INTERVAL = re.compile(r"[0-9]{1,9}\Z")


def url_host(url):
    """The host (and port) of an https URL, or None when the URL is blank, is
    not https, or its host is a template. Never the user info, path or query:
    a query can hold an API key."""
    if not isinstance(url, str):
        return None
    url = url.strip()
    match = _AUTHORITY.match(url)
    # The authority ends at / ? # or the end; anything else (a space) is not a URL.
    if not match or url[match.end():match.end() + 1] not in ("", "/", "?", "#"):
        return None
    # A template host ("${...}") holds characters _HOST refuses, so it is None too.
    host = match.group(1).rsplit("@", 1)[-1].lower()
    return host if _HOST.match(host) else None


def _text(content, key):
    value = content.get(key) if isinstance(content, dict) else None
    return value.strip() if isinstance(value, str) else ""


def to_public(entry, last_run):
    """The collector as a response shows it. ``entry`` is the gateway's
    ``{"name", "app", "disabled", "content"}``; only the allow-listed settings
    are read from the content."""
    content = entry.get("content") or {}
    interval = _text(content, "interval")
    return {
        "name": entry["name"],
        "app": entry.get("app") or "",
        "enabled": not entry.get("disabled"),
        "host": url_host(content.get("collect_url")),
        "interval": int(interval) if _INTERVAL.match(interval) else None,
        "index": _text(content, "index"),
        "sourcetype": _text(content, "sourcetype"),
        "account": _text(content, "account"),
        "last_run": last_run,
    }


def clone_settings(entry):
    """The keys a clone is created with: each of ``CLONE_KEYS`` the source holds
    as non-empty text."""
    content = entry.get("content") or {}
    return {key: content[key] for key in CLONE_KEYS
            if isinstance(content.get(key), str) and content[key].strip() != ""}


# --------------------------------------------------------------- the calls

def _same(a, b):
    return a.lower() == b.lower()


def _missing(name):
    return RequestError(404, "No collector named \"%s\". It may have been deleted: refresh the list."
                        % name)


def _last_run(statuses, name):
    try:
        text = statuses.read(name)
    except Exception:  # noqa: BLE001 - a file that cannot be read is "not run yet"
        return None
    return core.decode_last_run(text) if text is not None else None


def _list(gateway, statuses):
    return [to_public(entry, _last_run(statuses, entry["name"])) for entry in
            sorted(gateway.all(), key=lambda e: (e["name"].lower(), e["name"]))]


def _set_enabled(gateway, statuses, name, enable, audit):
    entry = gateway.read(name)
    if entry is None:
        raise _missing(name)
    (gateway.enable if enable else gateway.disable)(entry)
    audit("%s %s" % ("enabled" if enable else "disabled", name))
    after = gateway.read(name) or dict(entry, disabled=not enable)
    return 200, {"collector": to_public(after, _last_run(statuses, name))}


def _delete(gateway, statuses, name, audit):
    entry = gateway.read(name)
    if entry is None:
        raise _missing(name)
    gateway.delete(entry)
    try:
        statuses.delete(name)
    except Exception:  # noqa: BLE001 - the collector is gone; a stale record is harmless
        pass
    audit("deleted %s" % name)
    return 200, {"deleted": name}


def _clone(gateway, statuses, name, audit):
    entry = gateway.read(name)
    if entry is None:
        raise _missing(name)
    new = name + CLONE_SUFFIX
    if any(_same(existing["name"], new) for existing in gateway.all()):
        audit("refused to clone %s: %s already exists" % (name, new))
        raise RequestError(409, "A collector named \"%s\" already exists. Rename or delete it, then "
                                "clone again." % new)
    try:
        made = gateway.clone(entry, new, clone_settings(entry))
    except CollectorStoreError as error:
        if error.status != 409:
            raise
        # Created between the check and the write.
        raise RequestError(409, "A collector named \"%s\" already exists. Rename or delete it, then "
                                "clone again." % new)
    audit("cloned %s as %s" % (name, new))
    return 201, {"collector": to_public(made, None)}


def _privileged(gateway):
    """True, False, or None when the caller could not be looked up."""
    try:
        context = gateway.caller()
    except CollectorStoreError:
        return None
    return statecore.holds_state_access(context) if isinstance(context, dict) else None


def handle_request(method, body, gateway, statuses, user="unknown", log=None):
    """``(status, payload)`` for one request, never raising for a request the
    caller got wrong. ``gateway`` is ``restcollector_collectors.Collectors``;
    ``statuses`` reads and deletes a collector's last-run record by name;
    ``log(text)`` receives the audit line (names only, never a value).

    A caller without admin or sc_admin is refused any change before anything is
    sent to splunkd, so a user never gets a half-done clone, and is told why in
    words whatever splunkd itself would say.
    """
    def audit(text):
        if log is not None:
            log("collectors endpoint: %s %s" % (statecore._printable(str(user)), text))

    try:
        if method == "GET":
            try:
                collectors = _list(gateway, statuses)
            except CollectorStoreError as error:
                # splunkd hides the inputs from a role it does not allow, with a
                # 403 or an empty list: show that role the (empty) list, read-only.
                if error.status != 403:
                    raise
                collectors = []
            privileged = _privileged(gateway)
            if privileged is None:
                raise CollectorStoreError(0)
            return 200, {"collectors": collectors, "can_edit": privileged}
        if method != "POST":
            return 405, error_payload("Use GET to list collectors and POST to enable, disable, "
                                      "delete or clone one.")
        action, name = parse_request(body)
        privileged = _privileged(gateway)
        if privileged is None:
            raise CollectorStoreError(0)
        if not privileged:
            audit("was refused %s: the caller holds neither admin nor sc_admin" % action)
            return 403, error_payload(FORBIDDEN)
        if action in ("enable", "disable"):
            return _set_enabled(gateway, statuses, name, action == "enable", audit)
        if action == "delete":
            return _delete(gateway, statuses, name, audit)
        return _clone(gateway, statuses, name, audit)
    except RequestError as error:
        return error.status, error_payload(error.message)
    except CollectorStoreError as error:
        if getattr(error, "ambiguous", False):
            return 409, error_payload("More than one app holds a collector with this name, so it "
                                      "cannot be told apart here. Change it under Settings > Data "
                                      "inputs, or rename one of them.")
        if error.status == 403:
            audit("was refused: splunkd answered HTTP 403")
            return 403, error_payload(FORBIDDEN)
        audit("failed: splunkd answered HTTP %d" % error.status)
        return 503, error_payload("The collectors could not be read or changed%s; check that Splunk "
                                  "is running and try again."
                                  % (" (HTTP %d)" % error.status if error.status else ""))
