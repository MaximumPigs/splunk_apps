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

"""Accounts in splunkd, through the vendored Splunk SDK.

An account is one stanza of ``restcollector_accounts.conf`` (its settings) and
the entries of the storage/passwords realm ``restcollector_account_<name>``
(its secrets). Every call is made with the caller's own session key (the
input's for a run, the signed-in user's for the REST endpoint) in the app's
namespace, so splunkd decides what the caller may read and change.

An error from the SDK is never passed on (its text holds splunkd's message and
can hold the request path): it becomes ``AccountStoreError`` with the HTTP
status only, and "no such stanza" (404) is kept apart from a failed store.
"""

import json
import urllib.parse

from splunklib import binding, client

import restcollector_secrets as secrets
from restcollector_auth_core import (
    ACCOUNT_SETTING_NAMES, KEY_IDENTITY_NAMES, REALM_PREFIX, AccountStoreError, SecretStoreError,
    account_realm)

CONF = "restcollector_accounts"
INPUT_KIND = "restcollector"
PATH_STANZAS = "configs/conf-" + CONF
READ_KEYS = ("authentication",) + ACCOUNT_SETTING_NAMES + KEY_IDENTITY_NAMES


def _quoted(text):
    # One path segment whatever the text holds; the SDK would turn a space into +.
    return binding.UrlEncoded(urllib.parse.quote(text, safe=""), skip_encode=True)


def _stanza_path(name):
    return binding.UrlEncoded(PATH_STANZAS + "/", skip_encode=True) + _quoted(name)


def _settings(entity):
    """The account's own settings out of a conf entity's content (splunkd adds
    ``disabled`` and ``eai:*`` keys, and every key the spec names)."""
    content = entity.content
    return {key: content[key] for key in READ_KEYS
            if key in content and isinstance(content[key], str)}


class Accounts(object):
    """read / all / create / update / delete / secret_names / read_secret /
    write_secret / delete_secret / collectors_using / caller, as
    ``accountscore.handle_request`` needs them."""

    def __init__(self, service, statuses, inputs_service):
        self._service = service
        self._statuses = statuses
        self._inputs_service = inputs_service

    def _call(self, action):
        del self._statuses[:]
        try:
            return action()
        except AccountStoreError:
            raise
        except binding.HTTPError as exc:
            raise AccountStoreError(exc.status) from None
        except Exception:
            # A malformed answer raises a varied set (ValueError, KeyError,
            # TypeError, ParseError, UnboundLocalError in the SDK's own list of
            # inputs) and the connection OSError or ssl errors; none may carry
            # its text out. The last status splunkd gave, when it was an error,
            # is still worth saying.
            failed = [status for status in self._statuses if status >= 400]
            raise AccountStoreError(failed[-1] if failed else 0) from None

    # settings --------------------------------------------------------
    def read(self, name):
        """The settings of one account, or ``None`` when there is no such stanza.

        One stanza by its name, never the listing, so a name from a setting
        cannot reach another account."""
        def get():
            try:
                return _settings(client.Stanza(self._service, _stanza_path(name)))
            except binding.HTTPError as exc:
                if exc.status == 404:
                    return None
                raise
        return self._call(get)

    def all(self):
        """``{name: settings}`` of every account, in one request."""
        def get():
            try:
                entities = client.ConfigurationFile(
                    self._service, PATH_STANZAS, state={"title": CONF}).list()
            except binding.HTTPError as exc:
                if exc.status == 404:
                    return {}  # no account was ever saved: the file does not exist yet
                raise
            # splunkd lists the [default] stanza of a conf file too.
            return {e.name: _settings(e) for e in entities if e.name != "default"}
        return self._call(get)

    def _file(self):
        return client.ConfigurationFile(self._service, PATH_STANZAS, state={"title": CONF})

    def create(self, name, settings):
        self._call(lambda: self._file().create(name, **settings))

    def update(self, name, settings):
        self._call(lambda: client.Stanza(self._service, _stanza_path(name),
                                         skip_refresh=True).update(**settings))

    def delete(self, name):
        def remove():
            try:
                client.Stanza(self._service, _stanza_path(name), skip_refresh=True).delete()
            except binding.HTTPError as exc:
                if exc.status != 404:
                    raise
        self._call(remove)

    # secrets ---------------------------------------------------------
    def all_secret_names(self):
        """``{account: {secret name}}``, and never a value.

        The SDK has no call that lists the names only: splunkd returns every
        entry of the app with its clear text password, and each value is
        dropped as it is read here. The realm is compared exactly, so
        ``restcollector_account_a`` never matches ``restcollector_account_ab``."""
        def names():
            found = {}
            for entry in self._service.storage_passwords.list():
                content = entry.content
                realm, username = content.get("realm"), content.get("username")
                if (isinstance(realm, str) and realm.startswith(REALM_PREFIX)
                        and len(realm) > len(REALM_PREFIX) and isinstance(username, str)):
                    found.setdefault(realm[len(REALM_PREFIX):], set()).add(username)
            return found
        return self._call(names)

    def secret_names(self, account):
        """The names of the secrets one account holds."""
        return self.all_secret_names().get(account, set())

    def read_secret(self, account, field):
        """One secret of one account by its full name, or ``None`` when there is none. The
        endpoint checks a stored HMAC key with it; the value is never answered or logged."""
        realm = account_realm(account)

        def read():
            try:
                return secrets.read_entry(self._service, self._statuses, realm, field)
            except SecretStoreError as error:
                raise AccountStoreError(error.status) from None
        return self._call(read)

    def write_secret(self, account, field, value):
        """Create the secret, or replace it when it exists (the call a rotated
        refresh token is saved with too: ``restcollector_secrets.write_entry``)."""
        realm = account_realm(account)

        def write():
            secrets.write_entry(self._service, realm, field, value)
        self._call(write)

    def delete_secret(self, account, field):
        def remove():
            try:
                self._service.storage_passwords.delete(field, account_realm(account))
            except KeyError:
                pass  # already gone
        self._call(remove)

    # who uses an account, and who is asking --------------------------
    def collectors_using(self, account):
        """The names of the collectors that name ``account``, disabled ones
        included, in any app (a collector may live in another app's local/)."""
        def read():
            found = []
            for entity in client.Inputs(self._inputs_service).list(INPUT_KIND, count=0):
                content = entity.content
                if (content.get("account") or "").strip() == account:
                    found.append(entity.name)
            return sorted(found)
        return self._call(read)

    def caller(self):
        """The signed-in caller's ``{"roles": [...], "capabilities": [...]}``, read
        with their own session (see ``current_context``)."""
        return self._call(lambda: current_context(self._service))


def current_context(service):
    """``{"roles": [...], "capabilities": [...]}`` of the signed-in user, from
    ``authentication/current-context``. The SDK has no call for the current
    user's context. Shared by the endpoints that decide who may change things;
    raises whatever the SDK raises, for the caller to map to its own error."""
    response = service.get("/services/authentication/current-context", output_mode="json")
    entries = json.loads(response.body.read().decode("utf-8")).get("entry") or []
    content = (entries[0].get("content") if entries else None) or {}
    return {"roles": content.get("roles") or [], "capabilities": content.get("capabilities") or []}


def _built(server_uri, session_key, transport):
    statuses = []
    service = secrets.make_service(server_uri, session_key, AccountStoreError, transport, statuses)
    return service, statuses


def make_accounts(server_uri, session_key, transport=None):
    """An ``Accounts`` using ``session_key``; refuses anything but an https
    management URL (so the session key goes to splunkd and nowhere else)."""
    service, statuses = _built(server_uri, session_key, transport)
    inputs_service = secrets.make_service(server_uri, session_key, AccountStoreError, transport,
                                          statuses, owner="-", app="-")
    return Accounts(service, statuses, inputs_service)


def make_account_reader(server_uri, session_key, transport=None):
    """``read(name) -> dict | None`` for the input: the account's settings, or
    ``None`` when it does not exist. Raises ``AccountStoreError``."""
    service, statuses = _built(server_uri, session_key, transport)
    return Accounts(service, statuses, service).read
