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

"""The REST endpoint behind the Configuration page's Logging tab: read and
change the log level of the modular input.

No splunklib import, so it is unit tested without Splunk. The calls to splunkd
are in restcollector_settings (the SDK adapter, the ``gateway`` here), the
endpoint's script is restcollector_settings_rest. ``parse_level`` is also what
the input reads the level with, so the endpoint and the input share one
definition of a valid level.

Must remain valid on Python 3.9 as well as 3.13.
"""

import restcollector_accountscore as accountscore
import restcollector_core as core
import restcollector_statecore as statecore
from restcollector_collectorscore import CollectorStoreError
from restcollector_statecore import RequestError, error_payload

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_LEVEL = "INFO"
MAX_REQUEST_BYTES = 4 * 1024
FORBIDDEN = ("You can see the settings but not change them: only the admin and sc_admin "
             "roles, or a role with the admin_all_objects capability, can change "
             "the log level.")
NO_SESSION = "Sign in to Splunk to see or change the settings."
LEVEL_RULE = "must be one of Debug, Info, Warning or Error"


def parse_level(text):
    """The level as ``DEBUG``, ``INFO``, ``WARNING`` or ``ERROR``. Case does not
    matter and blank means the default. Anything else is a ``SettingError``
    (never holding the text)."""
    if text is None:
        return DEFAULT_LEVEL
    if not isinstance(text, str):
        raise core.SettingError("loglevel", LEVEL_RULE)
    level = text.strip().upper()
    if level == "":
        return DEFAULT_LEVEL
    if level not in LEVELS:
        raise core.SettingError("loglevel", LEVEL_RULE)
    return level


def _privileged(gateway):
    """True, False, or None when the caller could not be looked up."""
    try:
        context = gateway.caller()
    except CollectorStoreError:
        return None
    return statecore.holds_state_access(context) if isinstance(context, dict) else None


def _answer(level, can_edit):
    return {"logging": {"loglevel": level}, "can_edit": can_edit}


def _stored_level(gateway):
    """The saved level; an unreadable value in the conf is shown as the
    default, which is what the input then uses."""
    try:
        return parse_level(gateway.read_level())
    except core.SettingError:
        return DEFAULT_LEVEL


def handle_request(method, body, gateway, user="unknown", log=None):
    """``(status, payload)`` for one request, never raising for a request the
    caller got wrong. ``gateway`` is ``restcollector_settings.Settings``;
    ``log(text)`` receives the audit line."""
    def audit(text):
        if log is not None:
            log("settings endpoint: %s %s" % (statecore._printable(str(user)), text))

    try:
        if method == "GET":
            privileged = _privileged(gateway)
            if privileged is None:
                raise CollectorStoreError(0)
            return 200, _answer(_stored_level(gateway), privileged)
        if method != "POST":
            return 405, error_payload("Use GET to read the settings and POST to change the log "
                                      "level.")
        data = accountscore.parse_body(body, MAX_REQUEST_BYTES)
        for key in data:
            if key != "loglevel":
                shown = key if isinstance(key, str) and key.isalnum() and key.isascii() and len(key) <= 64 else "A key"
                raise RequestError(400, "%s is not a setting. Send only loglevel: %s."
                                   % (shown, ", ".join(l.title() for l in LEVELS)))
        value = data.get("loglevel")
        if not isinstance(value, str) or value.strip() == "":
            raise RequestError(400, "loglevel must be text: %s." % ", ".join(l.title() for l in LEVELS))
        try:
            level = parse_level(value)
        except core.SettingError:
            raise RequestError(400, "loglevel must be one of %s." % ", ".join(l.title() for l in LEVELS))
        privileged = _privileged(gateway)
        if privileged is None:
            raise CollectorStoreError(0)
        if not privileged:
            audit("was refused changing the log level: the caller holds neither admin nor sc_admin")
            return 403, error_payload(FORBIDDEN)
        gateway.write_level(level)
        audit("set the log level to %s" % level)
        return 200, _answer(_stored_level(gateway), True)
    except RequestError as error:
        return error.status, error_payload(error.message)
    except CollectorStoreError as error:
        if error.status == 403:
            audit("was refused: splunkd answered HTTP 403")
            return 403, error_payload(FORBIDDEN)
        audit("failed: splunkd answered HTTP %d" % error.status)
        return 503, error_payload("The settings could not be read or saved%s; check that Splunk "
                                  "is running and try again."
                                  % (" (HTTP %d)" % error.status if error.status else ""))
