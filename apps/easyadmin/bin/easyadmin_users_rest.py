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

"""REST endpoint behind the Easy Admin user management page.

A thin wrapper like easyadmin_rest: the model, validation and the write rules
live in easyadmin_users_core, which imports nothing from Splunk. Every call to
splunkd is made with the calling user's session token, so splunkd applies that
user's own capabilities (edit_user, and which roles they may grant).

This handler has its own script because splunkd's persistent-handler loader
refuses a script that defines more than one PersistentServerConnectionApplication
subclass. The shared gateway is therefore imported as a module, never by class
name (see easyadmin_apps_rest).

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
import easyadmin_rest as roles_rest  # noqa: E402  (a module, so its handler class stays out of this one)
import easyadmin_users_core as users_core  # noqa: E402

logger = logging.getLogger("easyadmin")


class UsersGateway(roles_rest.SplunkdGateway):
    """The splunkd calls easyadmin_users_core needs, made as the calling user."""

    def current_context(self):
        # Overridden, as AppsGateway does, so this script never depends on a
        # change to easyadmin_rest: the page needs the username to warn about
        # editing the caller's own account.
        content = self._context_content()
        if not content:
            return {}
        username = content.get("username")
        return {"username": username,
                "capabilities": core.as_list(content.get("capabilities")),
                "roles": core.as_list(content.get("roles")),
                "theme": self._user_theme(username)}

    def list_users(self):
        # count=0 lifts the default page size of 30. splunkd lists only the
        # users the caller may see, which is all the page shows.
        return self._entries(self._request("/services/authentication/users",
                                           getargs={"count": 0}))

    def list_apps(self):
        return self._entries(self._request("/services/apps/local", getargs={"count": 0}))

    def get_user(self, name):
        try:
            entries = self._entries(self._request(
                "/services/authentication/users/%s" % quote(name, safe="")))
        except core.GatewayError as error:
            if error.status != 404:
                raise
            # simpleRequest's own 404 text is just the URL it called.
            entries = []
        if not entries:
            raise core.GatewayError("User %s was not found." % name, status=404)
        return entries[0]["content"]

    def update_user(self, name, postargs):
        # simpleRequest only accepts a dict and sends a list value as one form
        # value per item (knowledge/lessons/python-simplerequest-postargs-dict.md).
        # The core never writes an empty list: a user keeps at least one role.
        body = {}
        for field, value in postargs.items():
            body[field] = list(value) if isinstance(value, (list, tuple)) else value
        self._request("/services/authentication/users/%s" % quote(name, safe=""),
                      method="POST", postargs=body)


class UsersHandler(PersistentServerConnectionApplication):
    """GET returns the user model; POST applies a list of changes."""

    def __init__(self, command_line, command_arg):
        PersistentServerConnectionApplication.__init__(self)
        roles_rest._configure_logging()

    def handle(self, in_string):
        try:
            if isinstance(in_string, bytes):
                in_string = in_string.decode("utf-8", "replace")
            request = json.loads(in_string)
            session = request.get("session") or {}
            status, payload = users_core.handle_request(
                request.get("method"),
                request.get("payload"),
                UsersGateway(session.get("authtoken")),
                user=session.get("user") or "unknown",
            )
        except Exception:  # pylint: disable=broad-except
            # Never leak a traceback to the browser; the detail goes to the log.
            logger.exception("Unhandled error in user management endpoint")
            status, payload = 500, core.error_payload(
                "Easy Admin hit an unexpected error. See easyadmin.log on the search head.")
        return {
            "status": status,
            "payload": json.dumps(payload),
            "headers": {"Content-Type": "application/json"},
        }
