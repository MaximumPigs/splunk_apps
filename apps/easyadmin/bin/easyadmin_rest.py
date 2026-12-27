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

"""REST endpoint behind the Easy Admin role management page.

A thin wrapper: routing, validation and the matrix logic live in
easyadmin_core, which imports nothing from Splunk so it can be unit tested.
This module only adapts splunkd's persistent-handler protocol and makes the
calls to splunkd.

Every call to splunkd is made with the *calling user's* session token
(restmap.conf leaves passSystemAuth off), so splunkd applies that user's own
capabilities. The app never elevates: someone who cannot edit a role in
Settings cannot edit it here either.

The one thing read outside splunkd is each default authorize.conf (etc/system/default and every
etc/apps/<app>/default), read-only, and only to tell a built-in role from one defined locally:
splunkd reports the same removable flag for both (observed on 10.6.1). Nothing from those files
reaches the browser except which of the roles the caller already lists is built-in.

Must remain valid on Python 3.9 as well as 3.13 - see python.required in
default/restmap.conf.
"""

import io
import json
import logging
import logging.handlers
import os
import sys

# splunkd starts persistent handlers with its own working directory, so the
# app's bin/ is not reliably importable until it is added here.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import splunk.rest as splunk_rest  # noqa: E402  (must follow the sys.path setup)
from splunk.persistconn.application import PersistentServerConnectionApplication  # noqa: E402

import easyadmin_conf_core as conf_core  # noqa: E402  (imports only easyadmin_core)
import easyadmin_core as core  # noqa: E402

logger = logging.getLogger("easyadmin")


def _configure_logging():
    """Log to var/log/splunk/easyadmin.log, which Splunk indexes into _internal.

    That file is the audit trail of role edits made through this app. Failing
    to open it must never take the endpoint down, hence the broad except.
    """
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    try:
        path = os.path.join(os.environ["SPLUNK_HOME"], "var", "log", "splunk", "easyadmin.log")
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=2)
        handler.setFormatter(core.AuditFormatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    except Exception:  # pylint: disable=broad-except
        logger.addHandler(logging.NullHandler())


def _error_text(content, fallback):
    """Extract splunkd's human-readable message from a JSON error body."""
    try:
        if isinstance(content, bytes):
            content = content.decode("utf-8", "replace")
        messages = json.loads(content).get("messages") or []
        text = "; ".join(m.get("text", "") for m in messages if isinstance(m, dict))
        return text or fallback
    except (AttributeError, TypeError, ValueError):
        return fallback


class SplunkdGateway(object):
    """The splunkd calls easyadmin_core needs, made as the calling user."""

    def __init__(self, session_key):
        self._session_key = session_key

    def _request(self, path, method="GET", getargs=None, postargs=None):
        getargs = dict(getargs or {})
        getargs["output_mode"] = "json"
        try:
            response, content = splunk_rest.simpleRequest(
                path,
                sessionKey=self._session_key,
                getargs=getargs,
                postargs=postargs,
                method=method,
                raiseAllErrors=False,
            )
        except UnicodeEncodeError:
            # Half a surrogate pair in a form value. What a person sends is refused before a save
            # starts, so this came from splunkd's own answer (a clone's copied attributes, say).
            raise core.GatewayError("a value holds a character that is not valid text, so it was "
                                    "not sent to Splunk", status=400)
        except Exception as error:  # pylint: disable=broad-except
            # simpleRequest raises its own exception types for 401/403/404 and
            # others; they carry statusCode. Anything else is a transport fault.
            status = getattr(error, "statusCode", None) or 502
            raise core.GatewayError(
                core.plain_refusal(error) or error.__class__.__name__, status=int(status))

        status = int(getattr(response, "status", 502))
        if status >= 400:
            raise core.GatewayError(
                _error_text(content, "splunkd returned HTTP %d for %s" % (status, path)),
                status=status,
            )
        if isinstance(content, bytes):
            content = content.decode("utf-8", "replace")
        try:
            return json.loads(content) if content and content.strip() else {}
        except ValueError:
            raise core.GatewayError("splunkd returned a non-JSON response for %s" % path)

    def _read(self, path, getargs=None):
        """The entries of splunkd's answer to a GET, or a GatewayError when it has another shape.

        Every entry needs a text name and a content object, and its id, acl, links and fields must
        have their usual types where present (see _entry_fault). One bad entry refuses the whole
        answer. It is not skipped, nor its content read as empty, because a save applies deltas to
        these answers (a role read as holding nothing is written with only the new grant), a
        deletion counts a role's users from them (a user left out could lose their last role, which
        deletes them) and a 404 means the role is gone.
        """
        document = self._request(path, getargs=getargs)
        entries = document.get("entry") if isinstance(document, dict) else None
        fault = None
        if not isinstance(document, dict):
            fault = "the answer is a %s" % type(document).__name__
        elif not isinstance(entries, list):
            fault = "its entry list is a %s" % type(entries).__name__
        else:
            for position, entry in enumerate(entries):
                wrong = _entry_fault(entry)
                if wrong:
                    fault = "entry %d %s" % (position, wrong)
                    break
        if fault:
            # Type names and a position only: nothing from the answer goes to the log or the page.
            logger.warning("Unexpected answer from splunkd for %s: %s", path, fault)
            # A clause, not a sentence: the pages put it inside their own.
            raise core.GatewayError("splunkd returned an unexpected answer for %s; "
                                    "see easyadmin.log on the search head" % path, status=502)
        return entries

    @staticmethod
    def _entries(entries):
        return [{"name": entry["name"], "content": entry["content"]} for entry in entries]

    def list_roles(self):
        # count=0 lifts the default page size of 30; the page shows every role.
        return self._entries(self._read("/services/authorization/roles", getargs={"count": 0}))

    def list_apps(self):
        # count=0 lifts the default page size. The list includes disabled and hidden apps (as
        # splunkd accepts them as a default app) but only those the caller may read.
        return self._entries(self._read("/services/apps/local", getargs={"count": 0}))

    def list_users(self):
        # Role management counts holders from this. count=0 lifts the page size of 30, and f=roles
        # drops each user's ~250 capabilities, which the counts do not need (observed with
        # | rest). UsersGateway overrides this without f: User management needs every field.
        return self._entries(self._read("/services/authentication/users",
                                        getargs={"count": 0, "f": "roles"}))

    def list_indexes(self):
        # datatype=all includes metrics indexes, which the default omits.
        return self._entries(self._read(
            "/services/data/indexes", getargs={"count": 0, "datatype": "all"}))

    def list_capabilities(self):
        # One entry whose content.capabilities lists every capability splunkd
        # defines, including those added by installed apps (249 on 10.6.1).
        entries = self._entries(self._read("/services/authorization/capabilities"))
        return core.as_list(entries[0]["content"].get("capabilities")) if entries else []

    def _context_content(self):
        """The caller's authentication/current-context content, or {} when none."""
        entries = self._entries(self._read("/services/authentication/current-context"))
        return entries[0]["content"] if entries else {}

    def caller_capabilities(self):
        # The capability checks need only this. A failed request still raises
        # GatewayError: callers must not treat it as "no capability".
        return core.as_list(self._context_content().get("capabilities"))

    def current_context(self):
        content = self._context_content()
        if not content:
            return {}
        return {"capabilities": core.as_list(content.get("capabilities")),
                "roles": core.as_list(content.get("roles"))}

    def get_role(self, name):
        try:
            entries = self._entries(self._read(
                "/services/authorization/roles/%s" % core.path_part(name)))
        except core.GatewayError as error:
            if error.status != 404:
                raise
            # simpleRequest's own 404 text is just the URL it called.
            entries = []
        if not entries:
            raise core.GatewayError("Role %s was not found." % name, status=404)
        return entries[0]["content"]

    @staticmethod
    def _postargs(fields):
        # simpleRequest only accepts a dict (it calls .items() on it) and sends
        # a list value as one form value per item. An empty list is sent as a
        # single empty value, which is how splunkd clears the attribute. A
        # string is sent as is. The live tests assert these against splunkd.
        postargs = {}
        for field, value in fields.items():
            if isinstance(value, (list, tuple)):
                postargs[field] = list(value) if value else ""
            else:
                postargs[field] = value
        return postargs

    def update_role(self, name, fields):
        self._request("/services/authorization/roles/%s" % core.path_part(name),
                      method="POST", postargs=self._postargs(fields))

    def list_role_prefs(self):
        """Every role's user-prefs stanza (where its default app is kept), with its acl.

        One request lists them all (observed on 10.6.1: 1,769 stanzas in 0.1 s). splunkd works
        ``acl.can_write`` out for the caller, so it is right for an account that can write
        through admin_all_objects or an imported role, which a comparison of names is not. A role
        with no default app has no stanza. splunkd leaves a deleted role's stanza behind, so one
        deleted elsewhere (or by an account that cannot write preferences) is still listed.
        f=disabled drops what the page does not need; the acl still comes.
        """
        document = self._request(
            "/servicesNS/nobody/user-prefs/configs/conf-user-prefs",
            getargs={"count": 0, "search": "name=role_*", "f": "disabled"})
        # An answer of another shape is a GatewayError, which the caller logs and ignores: any
        # other exception would fail the whole page for a lookup that only adds a courtesy lock.
        entries = document.get("entry") if isinstance(document, dict) else None
        if entries is None and isinstance(document, dict):
            entries = []
        if not isinstance(entries, list):
            raise core.GatewayError("splunkd returned an unexpected list of user preferences",
                                    status=502)
        return [{"name": entry.get("name"), "acl": entry.get("acl") or {}}
                for entry in entries if isinstance(entry, dict)]

    @staticmethod
    def _role_prefs_path(role):
        # One path segment, whatever the role's name holds.
        return "/servicesNS/nobody/user-prefs/configs/conf-user-prefs/%s" % core.path_part("role_" + role)

    def role_prefs(self, role):
        """One role's user-prefs stanza as ``{"acl": ..., "content": ...}``, or None when it has
        none (observed: 404) or the answer has no acl. Called after writes, so it must not raise
        anything but a GatewayError: the save's other results are already written."""
        try:
            document = self._request(self._role_prefs_path(role))
        except core.GatewayError as error:
            if error.status != 404:
                raise
            return None
        entries = document.get("entry") if isinstance(document, dict) else None
        first = entries[0] if isinstance(entries, list) and entries else None
        acl = first.get("acl") if isinstance(first, dict) else None
        if not isinstance(acl, dict) or not acl:
            return None
        content = first.get("content")
        return {"acl": acl, "content": content if isinstance(content, dict) else {}}

    def role_prefs_acl(self, role):
        """One role's user-prefs acl, or None (see role_prefs)."""
        prefs = self.role_prefs(role)
        return prefs["acl"] if prefs else None

    def delete_role_prefs(self, role):
        # The stanza of a role that was just deleted, with the caller's own token: splunkd refuses
        # an account without admin_all_objects with 403 (observed on 10.6.1).
        self._request(self._role_prefs_path(role), method="DELETE")

    def delete_role(self, name):
        # With the caller's own token, so splunkd's edit_roles check applies. The name is quoted
        # into one path segment; core has already refused "." and "..".
        self._request("/services/authorization/roles/%s" % core.path_part(name), method="DELETE")

    def default_role_names(self):
        """The names of the roles a default authorize.conf defines (built-in roles).

        Raises when etc/system/default/authorize.conf cannot be read: the page then fails closed
        and offers no Delete, rather than guessing which roles are built-in.
        """
        etc = os.path.join(os.environ["SPLUNK_HOME"], "etc")
        etc_real = os.path.realpath(etc)
        system = _read_default_authorize(
            os.path.join(etc, "system", "default", "authorize.conf"), etc_real)
        if system is None:
            raise core.GatewayError("etc/system/default/authorize.conf could not be read.")
        texts = [system]
        try:
            apps = sorted(os.listdir(os.path.join(etc, "apps")))
        except OSError:
            apps = []
        for app in apps:
            # A directory name from listdir: never a path from the request.
            text = _read_default_authorize(
                os.path.join(etc, "apps", app, "default", "authorize.conf"), etc_real)
            if text is not None:
                texts.append(text)
        return core.default_role_names(texts)

    def create_role(self, name, fields):
        # One POST to the collection with the caller's own token, so splunkd's own checks
        # (edit_roles, or edit_roles_grantable and its limits) decide, and a create refused for
        # its own checks leaves no role behind (observed). A create that carries defaultApp
        # (kept in user-prefs, which only some roles can write) was refused with HTTP 403
        # and still made the role (observed), so core never sends defaultApp here: it writes
        # it afterwards. The name is in the body, never in a path.
        postargs = self._postargs(fields)
        postargs["name"] = name
        self._request("/services/authorization/roles", method="POST", postargs=postargs)


def _entry_fault(entry):
    """What is wrong with one entry of a splunkd answer, or None."""
    if not isinstance(entry, dict):
        return "is a %s" % type(entry).__name__
    name = entry.get("name")
    if not isinstance(name, str) or not name:
        return "has no text name"
    if not core.is_encodable(name):
        return "has a name that is not valid text"
    if not isinstance(entry.get("content"), dict):
        return "has no content object"
    for key in ("acl", "links", "fields"):
        value = entry.get(key)
        if value is not None and not isinstance(value, dict):
            return "has a %s as its %s" % (type(value).__name__, key)
    # The parts of those the app management page takes apart: one object it cannot read would
    # otherwise fail the whole page. splunkd leaves out, or nulls, what an object has none of.
    if not isinstance(entry.get("id"), (str, type(None))):
        return "has a %s as its id" % type(entry["id"]).__name__
    perms = (entry.get("acl") or {}).get("perms")
    if perms is not None and not isinstance(perms, dict):
        return "has a %s as its acl.perms" % type(perms).__name__
    for key in ("required", "optional", "wildcard"):
        names = (entry.get("fields") or {}).get(key)
        if names is not None and not (isinstance(names, list) and all(isinstance(n, str) for n in names)):
            return "has something other than a list of names as its fields.%s" % key
    return None


def _read_default_authorize(path, etc_real):
    """The text of one default authorize.conf, or None when it is missing, links outside etc/,
    or is longer than the limit the Configuration precedence reader applies."""
    try:
        if not os.path.isfile(path):
            return None
        real = os.path.realpath(path)
        if not real.startswith(etc_real + os.sep):
            logger.warning("Skipped %s: it links outside etc/", path)
            return None
        with io.open(path, encoding="utf-8", errors="replace") as handle:
            # One character past the limit, rather than trusting a size checked earlier.
            text = handle.read(conf_core.MAX_FILE_CHARS + 1)
    except (IOError, OSError) as error:
        logger.info("Could not read %s: %s", path, error)
        return None
    if len(text) > conf_core.MAX_FILE_CHARS:
        logger.warning("Skipped %s: longer than %d characters", path, conf_core.MAX_FILE_CHARS)
        return None
    return text


class RolesHandler(PersistentServerConnectionApplication):
    """GET returns every tab of the role model; POST creates new roles, applies a list of changes
    and deletes roles."""

    def __init__(self, command_line, command_arg):
        PersistentServerConnectionApplication.__init__(self)
        _configure_logging()

    def handle(self, in_string):
        try:
            if isinstance(in_string, bytes):
                in_string = in_string.decode("utf-8", "replace")
            request = json.loads(in_string)
            session = request.get("session") or {}
            status, payload = core.handle_request(
                request.get("method"),
                request.get("payload"),
                SplunkdGateway(session.get("authtoken")),
                user=session.get("user") or "unknown",
            )
        except Exception:  # pylint: disable=broad-except
            # Never leak a traceback to the browser; the detail goes to the log.
            logger.exception("Unhandled error in role management endpoint")
            status, payload = 500, core.error_payload(
                "Easy Admin hit an unexpected error. See easyadmin.log on the search head.")
        return {
            "status": status,
            "payload": json.dumps(payload),
            "headers": {"Content-Type": "application/json"},
        }
