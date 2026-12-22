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

"""The checks made when a collector is saved: one function that the modular
input's validation (Settings > Data inputs) and the collectors endpoint (the
Inputs page's form) both call, so a collector is refused by the same rules
whichever way it is saved.

No splunklib import: the account is read through ``read_account``, which the
caller supplies (the input's session, or the signed-in user's). Must remain
valid on Python 3.9 as well as 3.13.
"""

import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_discovercore as discovercore
import restcollector_paginationcore as paging
import restcollector_resultscore as resultscore
import restcollector_retrycore as retry
import restcollector_schema as schema
import restcollector_statecore as statecore


def check_typed(parameters):
    """Raise ``SettingError`` for the first applicable setting whose typed rule fails: the rules
    the browser form checks as you type (schema file). Rules that need the server (templates,
    conditions, the account) are made by ``check_collector``."""
    found = schema.first_problem(parameters)
    if found:
        raise core.SettingError(found[0], found[1])


def resolve_account(account, read_account, warn=None):
    """``(auth, known)`` for saving a collector: the account's settings. A name that does not
    exist is refused. When the accounts cannot be read at all, the checks that need the account's
    type are dropped (``known`` False: every placeholder is allowed) and each run makes them;
    ``warn(status)`` says so in the log."""
    if not account:
        return auth_core.NO_AUTH, True
    try:
        raw = read_account(account)
    except auth_core.AccountStoreError as exc:
        if warn:
            warn(account, exc.status)
        return auth_core.NO_AUTH._replace(type="login"), False
    if raw is None:
        raise core.SettingError("account", "no account named %s exists; create it first (see the "
                                           "README's Accounts)" % account)
    try:
        return auth_core.parse_account(raw), True
    except core.SettingError as exc:
        raise core.SettingError("account", "the account %s is not valid: %s; change it first"
                                % (account, exc))


def check_collector(parameters, read_account, warn=None, typed=True):
    """Raise ``SettingError`` (naming the setting, never its value) unless ``parameters`` is a
    collector that can run."""
    account = core.parse_account_setting(parameters)
    auth, known = resolve_account(account, read_account, warn)
    settings = core.parse_settings(
        parameters, item_fields=discovercore.discover_type(parameters) != "none",
        authentication=auth.type, has_account=bool(account))
    pagination = paging.parse_pagination(parameters)
    if known:
        auth_core.check_against_collector(auth, settings, pagination)
    discovercore.parse_discover(parameters, settings, auth if known else None)
    retry.parse_retry(parameters)
    statecore.parse_state(parameters)
    # The result settings (event_fields and its templates, the header list, the flag) are refused
    # here with their own messages, before the typed rules.
    resultscore.parse_results(parameters, item_fields=discovercore.discover_type(parameters) != "none")
    # Last, so every setting the parsers know keeps its own message; this adds the common settings
    # (index, host, source, sourcetype) and the rules only the schema holds. ``typed=False`` is for
    # the test that holds the schema's rules against the parsers'.
    if typed:
        check_typed(parameters)
