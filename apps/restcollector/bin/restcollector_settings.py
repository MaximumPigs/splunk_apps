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

"""The log level setting in splunkd, through the vendored Splunk SDK.

One stanza of ``restcollector_settings.conf``, ``[logging]``. Read by the input
at the start of a run (with its own session) and by the REST endpoint (with the
signed-in user's). An error from the SDK is never passed on: it becomes
``CollectorStoreError`` with the HTTP status only, and a missing stanza (404) is
kept apart from a failed store.
"""

from splunklib import binding, client

import restcollector_accounts as accounts
import restcollector_secrets as secrets
from restcollector_collectorscore import CollectorStoreError

CONF = "restcollector_settings"
STANZA = "logging"
KEY = "loglevel"
PATH_STANZA = "configs/conf-%s/%s" % (CONF, STANZA)


class Settings(object):
    """read_level / write_level / caller, as ``settingscore.handle_request``
    needs them."""

    def __init__(self, service, statuses):
        self._service = service
        self._statuses = statuses

    def _call(self, action):
        del self._statuses[:]
        try:
            return action()
        except CollectorStoreError:
            raise
        except binding.HTTPError as exc:
            raise CollectorStoreError(exc.status) from None
        except Exception:
            failed = [status for status in self._statuses if status >= 400]
            raise CollectorStoreError(failed[-1] if failed else 0) from None

    def read_level(self):
        """The saved ``loglevel`` text, or ``None`` when the stanza or the key is
        missing (the shipped default/ file always has it)."""
        def get():
            try:
                content = client.Stanza(self._service, PATH_STANZA).content
            except binding.HTTPError as exc:
                if exc.status == 404:
                    return None
                raise
            value = content.get(KEY)
            return value if isinstance(value, str) else None
        return self._call(get)

    def write_level(self, level):
        self._call(lambda: client.Stanza(self._service, PATH_STANZA,
                                         skip_refresh=True).update(**{KEY: level}))

    def caller(self):
        return self._call(lambda: accounts.current_context(self._service))


def make_settings(server_uri, session_key, transport=None):
    """A ``Settings`` using ``session_key``; refuses anything but an https
    management URL."""
    statuses = []
    service = secrets.make_service(server_uri, session_key, CollectorStoreError, transport,
                                   statuses)
    return Settings(service, statuses)


def make_level_reader(server_uri, session_key, transport=None):
    """``read() -> str | None`` for the input: the saved level text. Raises
    ``CollectorStoreError``."""
    return make_settings(server_uri, session_key, transport).read_level
