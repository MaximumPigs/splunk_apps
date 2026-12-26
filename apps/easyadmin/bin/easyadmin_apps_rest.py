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

"""REST endpoint behind the Easy Admin app management page.

A thin wrapper like easyadmin_rest: the model, validation and the order of
writes live in easyadmin_apps_core, which imports nothing from Splunk. Every
call to splunkd is made with the calling user's session token.

This handler has its own script because splunkd's persistent-handler loader
refuses a script that defines more than one PersistentServerConnectionApplication
subclass, whatever restmap.conf's ``handler`` names (observed on 10.6.1:
"Error starting: More than one class implements
PersistentServerConnectionApplication", which took both endpoints down). The
shared gateway is therefore imported as a module, never by class name.

Must remain valid on Python 3.9 as well as 3.13.
"""

import base64
import binascii
import io
import json
import logging
import os
import shutil
import sys

try:  # Python 3
    from urllib.parse import quote
except ImportError:  # pragma: no cover - Splunk no longer ships Python 2
    from urllib import quote

# splunkd starts persistent handlers with its own working directory, so the
# app's bin/ is not reliably importable until it is added here.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from splunk.persistconn.application import PersistentServerConnectionApplication  # noqa: E402

import easyadmin_apps_core as apps_core  # noqa: E402
import easyadmin_conf_core as conf_core  # noqa: E402
import easyadmin_conf_rest as conf_rest  # noqa: E402  (a module: its handler class stays out of this one)
import easyadmin_core as core  # noqa: E402
import easyadmin_export_core as export_core  # noqa: E402
import easyadmin_rest as roles_rest  # noqa: E402  (a module, so its handler class stays out of this one)

logger = logging.getLogger("easyadmin")


class AppFolderReader(object):
    """Reads the files of one app's folder, read-only, for the export.

    ``app`` comes from the request, so it is only compared with the listing of
    etc/apps and never joined into a path as given. Symbolic links are not
    followed or packed (a link could point at any file the Splunk user can
    read), and the read stops at the caps in easyadmin_export_core.
    """

    def __init__(self, splunk_home):
        self._apps_dir = os.path.join(splunk_home, "etc", "apps")

    def read(self, app, folders=None):
        """[(path relative to the app, bytes, mode)] for every regular file.

        ``folders`` (a constant from easyadmin_export_core, never the request)
        limits the read to those top-level folders. The walk is pruned rather
        than the result filtered, so a big bin/ or lib/ that a configuration-only
        export leaves out does not count towards the caps or get read.
        """
        try:
            listed = os.listdir(self._apps_dir)
        except OSError:
            listed = []
        if app not in listed:
            raise core.GatewayError("No app named %s." % app[:100], status=404)
        root = os.path.join(self._apps_dir, app)
        root_real = os.path.realpath(root)
        entries = []
        total = 0
        for folder, dirs, names in os.walk(root, followlinks=False):
            # os.walk lists a link to a folder among dirs without following it.
            dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(folder, d)))
            if folders is not None and folder == root:
                dirs[:] = [d for d in dirs if d in folders]
                names = []
            for name in sorted(names):
                path = os.path.join(folder, name)
                real = os.path.realpath(path)
                if os.path.islink(path) or not real.startswith(root_real + os.sep):
                    logger.warning("Export skipped %s: a link", path)
                    continue
                try:
                    info = os.stat(path)
                    if not os.path.isfile(path):
                        continue
                    # One byte past what is left, rather than trusting the
                    # size read earlier: the file may have grown.
                    left = export_core.MAX_EXPORT_BYTES - total
                    with io.open(path, "rb") as handle:
                        data = handle.read(max(left, 0) + 1)
                except (IOError, OSError) as error:
                    logger.info("Export could not read %s: %s", path, error)
                    continue
                total += len(data)
                entries.append((os.path.relpath(path, root).replace(os.sep, "/"), data, info.st_mode & 0o777))
                if total > export_core.MAX_EXPORT_BYTES or len(entries) > export_core.MAX_EXPORT_FILES:
                    # Same refusal build_package makes; stopping here keeps the read bounded.
                    export_core.check_caps(entries)
        return entries


class AppsGateway(roles_rest.SplunkdGateway):
    """The splunkd calls easyadmin_apps_core needs, made as the calling user."""

    @staticmethod
    def _full_entries(entries):
        # The page needs each object's acl and links as well as its content:
        # the links say whether splunkd will move or delete it.
        return [{"name": entry["name"], "id": entry.get("id"),
                 "acl": entry.get("acl") or {}, "links": entry.get("links") or {},
                 # Which fields the endpoint accepts on create: a copy sends these.
                 "fields": entry.get("fields") or {},
                 "content": entry["content"]}
                for entry in entries]

    @staticmethod
    def _app_entries(entries):
        # Own list, not SplunkdGateway._entries (the role page uses that and
        # needs no acl): the page shows each app's own permissions.
        return [{"name": entry["name"], "content": entry["content"], "acl": entry.get("acl") or {}}
                for entry in entries]

    def list_apps(self):
        return self._app_entries(self._read("/services/apps/local", getargs={"count": 0}))

    def get_app(self, name):
        """One app as list_apps gives it, or GatewayError 404."""
        # ``name`` is checked by easyadmin_apps_core.parse_app_acls and quoted
        # here, so it cannot change the path.
        try:
            entries = self._app_entries(self._read("/services/apps/local/%s" % quote(name, safe="")))
        except core.GatewayError as error:
            if error.status != 404:
                raise
            entries = []
        if not entries:
            raise core.GatewayError("App not found.", status=404)
        return entries[0]

    def set_app_acl(self, name, postargs):
        # The caller's own token: splunkd decides whether they may change it.
        # ``postargs`` is built by easyadmin_apps_core.app_acl_postargs.
        self._request("/services/apps/local/%s/acl" % quote(name, safe=""), method="POST",
                      postargs=dict(postargs))

    def list_objects(self, endpoint):
        # -/- lists every app and every owner's objects the caller may see,
        # private ones included. f=disabled trims content to one field: a
        # dashboard's content holds its whole source, which the list does not
        # need (the details panel fetches one object in full).
        return self._full_entries(self._read(
            "/servicesNS/-/-/%s" % endpoint, getargs={"count": 0, "f": "disabled"}))

    def list_objects_full(self, endpoint):
        # As list_objects but with every field: a props-based object's stanza
        # and line are in its content, which f=disabled drops. Only the export
        # asks, for the five props types, whose content is small.
        return self._full_entries(self._read("/servicesNS/-/-/%s" % endpoint, getargs={"count": 0}))

    def list_role_names(self):
        return [e["name"] for e in self._entries(self._read(
            "/services/authorization/roles", getargs={"count": 0, "f": "imported_roles"}))]

    def list_user_names(self):
        return [e["name"] for e in self._entries(self._read(
            "/services/authentication/users", getargs={"count": 0, "f": "realname"}))]

    def current_context(self):
        content = self._context_content()
        username = content.get("username")
        return {"username": username,
                "capabilities": core.as_list(content.get("capabilities"))}

    def read_local_conf(self, conf, app):
        """The text of one app's local <conf>.conf, or None (see ConfFileReader.read_local)."""
        # One reader per gateway (one per request), so its listing of etc/apps
        # is shared by every file the model reads.
        if getattr(self, "_local_reader", None) is None:
            self._local_reader = conf_rest.ConfFileReader(os.environ["SPLUNK_HOME"])
        return self._local_reader.read_local(conf, app)

    def read_own_conf(self, conf, app, user, must_read=None):
        """The object's own layers of <conf>.conf: app default and local, owner's folder.

        ``must_read``: the layer whose file must be readable (see ConfFileReader.read_own_layers).
        """
        return conf_rest.ConfFileReader(os.environ["SPLUNK_HOME"]).read_own_layers(conf, app, user, must_read)

    def _export_reader(self):
        # One reader per gateway (one per request): it keeps the byte budget of the files it served.
        if getattr(self, "_object_reader", None) is None:
            self._object_reader = conf_rest.ConfFileReader(os.environ["SPLUNK_HOME"])
        return self._object_reader

    def read_object_file(self, app, user, kind, filename):
        """{layer: bytes} of one dashboard, menu, panel or data model file (see ConfFileReader)."""
        return self._export_reader().read_object_file(app, user, kind, filename)

    def read_lookup_file(self, app, user, name):
        """The bytes of one lookup table file, or None (see ConfFileReader)."""
        return self._export_reader().read_lookup_file(app, user, name)

    def read_own_meta(self, app, user):
        """{layer: text} of the metadata files for an app (see ConfFileReader)."""
        return self._export_reader().read_own_meta(app, user)

    def read_app_files(self, app, folders=None):
        """The files of one app's folder (see AppFolderReader)."""
        return AppFolderReader(os.environ["SPLUNK_HOME"]).read(app, folders)

    def get_object(self, path, full=False):
        # The path is built by easyadmin_apps_core.object_path from a known
        # type and quoted parts, never taken from the request as is.
        getargs = {} if full else {"f": "disabled"}
        try:
            entries = self._full_entries(self._read(path, getargs=getargs))
        except core.GatewayError as error:
            if error.status != 404:
                raise
            entries = []
        if not entries:
            raise core.GatewayError("Object not found.", status=404)
        return entries[0]

    def move_object(self, path, app, user):
        self._request(path + "/move", method="POST", postargs={"app": app, "user": user})

    def set_acl(self, path, postargs):
        self._request(path + "/acl", method="POST", postargs=postargs)

    def set_conf(self, ns, app, conf, stanza, postargs):
        # Writes only the posted keys of one stanza of <conf>.conf, in the
        # object's app (local, or the owner's folder for a private object).
        # The configs endpoint is used rather than the object type's own,
        # which refuses partial edits (see easyadmin_apps_core._apply_settings).
        # ``conf`` is chosen by the core from a fixed map, never from the
        # request: refuse anything else so it cannot alter the path.
        if not conf_core.CONF_NAME_RE.match(conf):
            raise core.GatewayError("Not a configuration file name.", status=400)
        self._request("/servicesNS/%s/%s/configs/conf-%s/%s" % (
            quote(ns, safe=""), quote(app, safe=""), conf, quote(stanza, safe="")),
            method="POST", postargs=dict(postargs))

    def set_enabled(self, path, disabled):
        # Only splunkd's own <object>/disable and /enable actions, with an
        # empty body. Never POST ``disabled=`` to the object itself: it needs
        # every required argument, and on a lookup definition it answered 404
        # and rewrote the stanza with only ``disabled = 1``, destroying it.
        self._request(path + ("/disable" if disabled else "/enable"), method="POST", postargs={})

    def delete_object(self, path):
        self._request(path, method="DELETE")

    def create_app(self, args):
        # A POST to the fixed collection, with the caller's token: splunkd
        # decides whether they may create apps. ``args`` is built by
        # easyadmin_apps_core.create_app_args from an allow-list of keys.
        self._request("/services/apps/local", method="POST", postargs=dict(args))

    def copy_lookup_file(self, source_path, ns, target, name):
        """Copy a lookup table file into ``target`` the way Splunk Web uploads one.

        splunkd refuses a source outside its staging folder ("Source file is
        outside of staging area", observed on 10.6.1), so the file is copied to
        $SPLUNK_HOME/var/run/splunk/lookup_tmp first and that path is posted.
        ``source_path`` is splunkd's own report for the object (read with the
        caller's token), not request data; it is still resolved and checked, so
        a link or an odd path cannot make the handler copy another file.
        """
        home = os.environ["SPLUNK_HOME"]
        real = os.path.realpath(source_path)
        if not (apps_core.lookup_source_ok(real, os.path.realpath(home)) and os.path.isfile(real)
                and not os.path.islink(source_path)):
            logger.warning("Lookup copy refused: %s is not a file in an app's lookups folder", source_path)
            raise core.GatewayError("splunkd reported a lookup file outside an app's lookups folder.", status=400)
        staging = os.path.join(home, "var", "run", "splunk", "lookup_tmp")
        if not os.path.isdir(staging):
            os.makedirs(staging)
        # A random prefix keeps two copies of the same name apart; the file's
        # own name keeps its extension, which splunkd checks.
        staged = os.path.join(staging, "%s_%s" % (binascii.hexlify(os.urandom(8)).decode("ascii"),
                                                   os.path.basename(real)))
        try:
            shutil.copyfile(real, staged)   # streamed, so a large file is not read into memory
            self._request("/servicesNS/%s/%s/data/lookup-table-files" % (quote(ns, safe=""), quote(target, safe="")),
                          method="POST", postargs={"name": name, "eai:data": staged})
        finally:
            try:
                os.remove(staged)
            except OSError:
                pass

    def restart_required(self):
        # splunkd keeps a message of this name while a restart is pending and
        # answers 404 when there is none (observed on 10.6.1).
        try:
            self._request("/services/messages/restart_required")
        except core.GatewayError as error:
            if error.status != 404:
                raise
            return False
        return True

    def create_object(self, collection, args):
        # simpleRequest needs a dict; list values go as repeated form fields.
        self._request(collection, method="POST", postargs=dict(args))


class AppsHandler(PersistentServerConnectionApplication):
    """GET returns the app model (or one object's settings); POST applies changes."""

    def __init__(self, command_line, command_arg):
        PersistentServerConnectionApplication.__init__(self)
        roles_rest._configure_logging()

    def handle(self, in_string):
        try:
            if isinstance(in_string, bytes):
                in_string = in_string.decode("utf-8", "replace")
            request = json.loads(in_string)
            session = request.get("session") or {}
            status, payload = apps_core.handle_request(
                request.get("method"),
                request.get("payload"),
                core.query_dict(request.get("query")),
                AppsGateway(session.get("authtoken")),
                user=session.get("user") or "unknown",
            )
        except Exception:  # pylint: disable=broad-except
            logger.exception("Unhandled error in app management endpoint")
            status, payload = 500, core.error_payload(
                "Easy Admin hit an unexpected error. See easyadmin.log on the search head.")
        if isinstance(payload, core.FileResult):
            try:
                headers, body = core.file_response(payload)
            except core.EasyAdminError as error:
                logger.exception("Export could not be sent as a file")
                status, payload = error.status, core.error_payload(str(error))
            else:
                # splunkd's persistent-handler protocol is JSON, so bytes travel as
                # payload_base64, which splunkd decodes before it answers: the browser
                # gets the archive itself, with these headers (observed on 10.6.1).
                return {"status": status, "payload_base64": base64.b64encode(body).decode("ascii"),
                        "headers": headers}
        return {
            "status": status,
            "payload": json.dumps(payload),
            "headers": {"Content-Type": "application/json"},
        }
