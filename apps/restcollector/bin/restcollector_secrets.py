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

"""Reads one secret from Splunk's storage/passwords with the input's own session.

The only part of authentication that talks to splunkd. It is written on the
standard library: the vendored SDK's HTTP layer asks for the installed
``splunk-sdk`` package's metadata, which a vendored copy does not have, so any
call through it fails inside splunkd's Python. An error text here is never
passed on (a urllib or splunkd message can hold the request path): a failure
becomes ``SecretStoreError`` with the HTTP status only.
"""

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

from restcollector_auth_core import APP, REALM, SecretStoreError, entity_name

# The management port answers on the loopback address with the self-signed
# certificate every Splunk installs, so the certificate of a loopback address
# cannot be verified; any other address is verified like every other call.
LOOPBACK = ("127.0.0.1", "localhost", "::1")
TIMEOUT = 30
MAX_ANSWER_BYTES = 1024 * 1024


def _context(host):
    context = ssl.create_default_context()
    if host in LOOPBACK:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def make_opener(host):
    """An opener that talks to splunkd directly and only there.

    ``build_opener`` would add a proxy from the environment (``https_proxy``)
    and follow redirects with every header, so the session key could reach a
    proxy, which on loopback is not even certificate-checked, or another
    host. Neither is wanted: no proxy handler and no redirect handler, so a
    3xx answer is an error like any other status.
    """
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler({}),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPSHandler(context=_context(host)),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def make_reader(server_uri, session_key, opener=None):
    """``read(name) -> str | None`` using the input's session key.

    Reads exactly one entry by name in the app's namespace, never the whole
    collection, so a name from a setting cannot address another entry.
    ``None`` means the entry does not exist.
    """
    parts = urllib.parse.urlsplit(server_uri or "")
    if parts.scheme != "https" or not parts.hostname or not session_key:
        raise SecretStoreError(0)
    base = "https://" + parts.netloc
    if opener is None:
        opener = make_opener(parts.hostname)

    def read(name):
        path = "/servicesNS/nobody/%s/storage/passwords/%s?output_mode=json" % (
            APP, urllib.parse.quote(entity_name(REALM, name), safe=""))
        request = urllib.request.Request(base + path, headers={
            "Authorization": "Splunk " + session_key, "Accept": "application/json"})
        try:
            with opener.open(request, timeout=TIMEOUT) as response:
                data = json.loads(response.read(MAX_ANSWER_BYTES).decode("utf-8"))
            return data["entry"][0]["content"]["clear_password"]
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if status == 404:
                return None
            raise SecretStoreError(status)
        except (KeyError, IndexError, TypeError, ValueError, OSError):
            raise SecretStoreError(0)
    return read
