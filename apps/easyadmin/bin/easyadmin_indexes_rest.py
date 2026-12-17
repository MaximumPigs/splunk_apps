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

"""REST endpoint behind the Easy Admin index management page.

A thin wrapper like easyadmin_users_rest: the model, validation and the write rules live in
easyadmin_indexes_core, which imports nothing from Splunk. Every call to splunkd is made with the
calling user's session token, so splunkd applies that user's own capabilities (indexes_edit) and the
index's own permissions. It talks only to the local splunkd.

This handler has its own script because splunkd's persistent-handler loader refuses a script that
defines more than one PersistentServerConnectionApplication subclass. The shared gateway is
therefore imported as a module, never by class name (see easyadmin_apps_rest).

Must remain valid on Python 3.9 as well as 3.13.
"""

import json
import logging
import os
import sys

try:  # Python 3
    from urllib.parse import quote
except ImportError:  # pragma: no cover - Splunk no longer ships Python 2
    from urllib import quote

# splunkd starts persistent handlers with its own working directory, so the
# app's bin/ is not reliably importable until it is added here.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from splunk.persistconn.application import PersistentServerConnectionApplication  # noqa: E402

import easyadmin_core as core  # noqa: E402
import easyadmin_indexes_core as indexes_core  # noqa: E402
import easyadmin_rest as roles_rest  # noqa: E402  (a module, so its handler class stays out of this one)

logger = logging.getLogger("easyadmin")


class IndexesGateway(roles_rest.SplunkdGateway):
    """The splunkd calls easyadmin_indexes_core needs, made as the calling user."""

    @staticmethod
    def _index_entries(document):
        # The shared _entries drops acl, and the app an index is defined in (acl.app) and whether
        # the caller may write it (acl.can_write) are what this page needs.
        return [{"name": entry.get("name"), "content": entry.get("content") or {},
                 "acl": entry.get("acl") or {}} for entry in document.get("entry") or []]

    def current_context(self):
        content = self._context_content()
        if not content:
            return {}
        return {"username": content.get("username"),
                "capabilities": core.as_list(content.get("capabilities")),
                "roles": core.as_list(content.get("roles"))}

    def list_indexes(self):
        # count=0 lifts the default page size of 30; datatype=all includes metrics indexes.
        return self._index_entries(self._request(
            "/services/data/indexes", getargs={"count": 0, "datatype": "all"}))

    def get_index(self, name):
        try:
            entries = self._index_entries(self._request(
                "/services/data/indexes/%s" % quote(name, safe="")))
        except core.GatewayError as error:
            if error.status != 404:
                raise
            # simpleRequest's own 404 text is just the URL it called.
            entries = []
        if not entries:
            raise core.GatewayError("Index %s was not found." % name, status=404)
        return entries[0]

    def list_apps(self):
        # The shared list drops acl, and which apps the caller can write (acl.can_write) is what
        # decides where a new index may be created. count=0 lifts the page size of 30.
        return self._index_entries(self._request("/services/apps/local", getargs={"count": 0}))

    def create_index(self, app, postargs):
        # The new index lives in the app in the path (its acl.app, observed). Quoted: an app name
        # cannot climb out of its segment. postargs is a plain dict, as simpleRequest wants.
        self._request("/servicesNS/nobody/%s/data/indexes" % quote(app, safe=""),
                      method="POST", postargs=dict(postargs))

    def update_index(self, app, name, postargs):
        # splunkd refuses a write to an index through any app but the one that defines it
        # (404 "The sourceApp=... doesn't equal callerApp=...", observed), so the path names
        # that app. Both parts are quoted: neither can climb out of its segment.
        self._request(
            "/servicesNS/nobody/%s/data/indexes/%s" % (quote(app, safe=""), quote(name, safe="")),
            method="POST", postargs=dict(postargs))


class IndexesHandler(PersistentServerConnectionApplication):
    """GET returns the index model; POST creates new indexes and applies a list of changes."""

    def __init__(self, command_line, command_arg):
        PersistentServerConnectionApplication.__init__(self)
        roles_rest._configure_logging()

    def handle(self, in_string):
        try:
            if isinstance(in_string, bytes):
                in_string = in_string.decode("utf-8", "replace")
            request = json.loads(in_string)
            session = request.get("session") or {}
            status, payload = indexes_core.handle_request(
                request.get("method"),
                request.get("payload"),
                IndexesGateway(session.get("authtoken")),
                user=session.get("user") or "unknown",
            )
        except Exception:  # pylint: disable=broad-except
            # Never leak a traceback to the browser; the detail goes to the log.
            logger.exception("Unhandled error in index management endpoint")
            status, payload = 500, core.error_payload(
                "Easy Admin hit an unexpected error. See easyadmin.log on the search head.")
        return {
            "status": status,
            "payload": json.dumps(payload),
            "headers": {"Content-Type": "application/json"},
        }
