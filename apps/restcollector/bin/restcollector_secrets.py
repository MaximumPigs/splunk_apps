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

"""Reads one secret of an account from Splunk's storage/passwords with the
input's own session, and writes one back (a rotated refresh token).

The only part of authentication that talks to splunkd, and it does so through
the vendored Splunk SDK (``splunklib.client``) with the input's session key, in
the app's namespace. The rule for this app: anything that reads or changes
splunkd state goes through the SDK with the caller's own session; hand-written
HTTP is used only where the SDK has no call for the job, with a comment naming
the missing call. Outbound calls to the collected APIs are not splunkd state
and stay on the standard library in ``restcollector_http``.

An error text from the SDK is never passed on (it holds splunkd's message and
can hold the request path): a failure becomes ``SecretStoreError`` with the
HTTP status only.
"""

import ssl
import urllib.parse

from splunklib import binding, client

from restcollector_auth_core import APP, SecretStoreError, account_realm, entity_name

# The management port answers on the loopback address with the self-signed
# certificate every Splunk installs, so the certificate of a loopback address
# cannot be verified; any other address is verified like every other call.
LOOPBACK = ("127.0.0.1", "localhost", "::1")
TIMEOUT = 30


def make_transport(host):
    """The SDK's own request function, with the certificate policy above.

    ``http.client`` underneath reads no proxy from the environment and follows
    no redirect, so the session key goes to splunkd and nowhere else.
    """
    if host in LOOPBACK:
        return binding.handler(timeout=TIMEOUT, verify=False)
    return binding.handler(timeout=TIMEOUT, verify=True, context=ssl.create_default_context())


def refuse_redirects(transport, statuses, error=SecretStoreError):
    """Turn a 3xx into a failure: the SDK accepts any status under 400 as an
    answer and would read the body of a redirect as the secret. A status of 400
    or more is left to the SDK, whose 404-to-KeyError mapping is the one used.
    Each status is appended to ``statuses`` so the reader can tell that 404
    from the KeyError the SDK also raises for an answer it cannot read."""
    def send(url, message, **kwargs):
        response = transport(url, message, **kwargs)
        status = response["status"]
        statuses.append(status)
        if status < 400 and not 200 <= status < 300:
            response["body"].close()
            raise error(status)
        return response
    return send


def make_service(server_uri, session_key, error=SecretStoreError, transport=None,
                 statuses=None, owner="nobody", app=APP):
    """An SDK ``Service`` that uses ``session_key`` and sends it to splunkd only.

    Refuses anything but an https management URL, and turns a 3xx into
    ``error`` (see ``refuse_redirects``); every status is appended to
    ``statuses``. Nothing is sent until the first call."""
    parts = urllib.parse.urlsplit(server_uri or "")
    try:
        port = parts.port
    except ValueError:
        raise error(0) from None
    if parts.scheme != "https" or not parts.hostname or not session_key or port == 0:
        raise error(0)
    statuses = [] if statuses is None else statuses
    return client.Service(
        scheme="https", host=parts.hostname, port=port or 8089, token=session_key,
        owner=owner, app=app,
        handler=refuse_redirects(transport or make_transport(parts.hostname), statuses, error))


def make_reader(server_uri, session_key, account, transport=None):
    """``read(name) -> str | None``: a secret of ``account``, using the input's
    session key.

    Reads exactly one entry by name in the account's realm and the app's
    namespace, never the whole collection, so a name from a setting cannot
    address another entry or another account's. ``None`` means the entry does
    not exist.
    """
    realm = account_realm(account)
    statuses = []
    service = make_service(server_uri, session_key, SecretStoreError, transport, statuses)

    def read(name):
        return read_entry(service, statuses, realm, name)
    return read


def read_entry(service, statuses, realm, name):
    """The secret ``name`` of ``realm``, or ``None`` when there is no such entry.

    The one copy of this call: a run reads its secrets with it and so does the accounts
    endpoint, to check a stored HMAC key. ``statuses`` is the list the service's handler
    appends to (``make_service``). Raises ``SecretStoreError`` with the status only."""
    # Percent-encoded here and passed as already encoded, so the name stays one path
    # segment ("/", "?", "#", ".." and a space included); the SDK would encode a space as "+".
    key = binding.UrlEncoded(
        urllib.parse.quote(entity_name(realm, name), safe=""), skip_encode=True)
    del statuses[:]
    try:
        value = service.storage_passwords[key].clear_password
    except KeyError:
        # Only splunkd's 404 means the entry does not exist; the SDK raises
        # KeyError for some unreadable 200 answers too, and those are failures.
        if statuses == [404]:
            return None
        raise SecretStoreError(0) from None
    except SecretStoreError:
        raise
    except binding.HTTPError as exc:
        raise SecretStoreError(exc.status) from None
    except Exception:
        # The SDK raises a varied set on a malformed answer (ParseError,
        # TypeError, AttributeError, ValueError) and the connection can
        # raise OSError or ssl errors; none may carry its text out.
        raise SecretStoreError(0) from None
    if not isinstance(value, str):
        raise SecretStoreError(0)  # an entry without a password is not "missing"
    return value


def write_entry(service, realm, name, value):
    """Create the secret ``name`` of ``realm``, or replace it when it exists.

    The one copy of this call: the accounts endpoint saves a secret with it and so does
    a run that saves a rotated refresh token. Raises the SDK's ``HTTPError`` for the
    caller to map to its own error (never passed on: its text can hold the path)."""
    try:
        service.storage_passwords.create(value, name, realm)
    except binding.HTTPError as exc:
        if exc.status != 409:
            raise
        key = binding.UrlEncoded(
            urllib.parse.quote(entity_name(realm, name), safe=""), skip_encode=True)
        client.StoragePassword(
            service, binding.UrlEncoded("storage/passwords/", skip_encode=True) + key,
            skip_refresh=True).update(password=value)


def make_writer(server_uri, session_key, account, transport=None):
    """``write(name, value)``: save a secret of ``account`` with the input's own
    session key, in the account's realm and the app's namespace. Raises
    ``SecretStoreError`` with the HTTP status only (0 when there is none); a 403
    is kept as 403, so a role that lacks the capability can be told so."""
    realm = account_realm(account)
    statuses = []
    service = make_service(server_uri, session_key, SecretStoreError, transport, statuses)

    def write(name, value):
        del statuses[:]
        try:
            write_entry(service, realm, name, value)
        except SecretStoreError:
            raise
        except binding.HTTPError as exc:
            raise SecretStoreError(exc.status) from None
        except Exception:
            # As in read: a malformed answer or a dropped connection raises a varied
            # set, and none may carry its text (it can hold the request path) out.
            failed = [status for status in statuses if status >= 400]
            raise SecretStoreError(failed[-1] if failed else 0) from None
    return write
