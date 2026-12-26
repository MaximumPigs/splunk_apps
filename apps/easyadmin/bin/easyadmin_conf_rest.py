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

"""REST endpoint behind the configuration precedence view.

Reads .conf files read-only, as ``splunk btool`` does, because splunkd's REST
API returns only merged values (see easyadmin_conf_core). Only these folders
are read, and only files named <conf>.conf in them:

    $SPLUNK_HOME/etc/system/default and local
    $SPLUNK_HOME/etc/apps/<app>/default and local

The conf name is checked against a strict pattern before any path is built,
app directory names come from listing etc/apps (never from the request), and
nothing is ever written. Reading files bypasses splunkd's per-object
permissions, so the core refuses callers without admin_all_objects; the
caller's capabilities come from splunkd with their own session token.

One handler class per script: splunkd refuses a persist script that defines
two (see easyadmin_apps_rest).

Must remain valid on Python 3.9 as well as 3.13.
"""

import io
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from splunk.persistconn.application import PersistentServerConnectionApplication  # noqa: E402

import easyadmin_conf_core as conf_core  # noqa: E402
import easyadmin_core as core  # noqa: E402
import easyadmin_export_core as export_core  # noqa: E402
import easyadmin_rest as roles_rest  # noqa: E402  (a module, so its handler class stays out of this one)

logger = logging.getLogger("easyadmin")

# The folders below default/, local/ and a user's local/ that the knowledge
# object export reads, by the kind the code asks for (never from the request).
OBJECT_KINDS = {"views": ("data", "ui", "views"), "nav": ("data", "ui", "nav"),
                "panels": ("data", "ui", "panels"), "models": ("data", "models")}


class ConfFileReader(object):
    """Reads <conf>.conf from each default and local folder, read-only."""

    def __init__(self, splunk_home):
        self._etc = os.path.join(splunk_home, "etc")
        self._etc_real = os.path.realpath(self._etc)
        self._app_names = None
        self._served = 0   # bytes of object files read so far, against the export cap

    def _apps(self):
        """The directory names in etc/apps, listed once per reader.

        The model asks for one file per (conf, app) pair, a few hundred times.
        """
        if self._app_names is None:
            try:
                self._app_names = os.listdir(os.path.join(self._etc, "apps"))
            except OSError:
                self._app_names = []
        return self._app_names

    def _layers(self):
        """(app, layer, folder) for every folder that can hold .conf files."""
        system = os.path.join(self._etc, "system")
        yield conf_core.SYSTEM, "local", os.path.join(system, "local")
        yield conf_core.SYSTEM, "default", os.path.join(system, "default")
        apps = os.path.join(self._etc, "apps")
        try:
            names = os.listdir(apps)
        except OSError:
            names = []
        for name in names:
            # A directory name, never a path: listdir gives no separators,
            # and "." / ".." are not returned.
            for layer in ("local", "default"):
                yield name, layer, os.path.join(apps, name, layer)

    def list_confs(self):
        found = set()
        for _app, _layer, folder in self._layers():
            try:
                entries = os.listdir(folder)
            except OSError:
                continue
            for entry in entries:
                if entry.endswith(".conf"):
                    stem = entry[:-5]
                    if conf_core.CONF_NAME_RE.match(stem):
                        found.add(stem)
        return sorted(found)

    def _inside_etc(self, path):
        """False for a path that a symbolic link takes outside etc/."""
        real = os.path.realpath(path)
        return real == self._etc_real or real.startswith(self._etc_real + os.sep)

    def _read(self, path):
        """The text of one .conf file, or None (missing, outside etc/, too long)."""
        return self._read_or_why(path)[0]

    def _read_or_why(self, path):
        """(text, why) of one .conf file: ``why`` says what kept a file from being read.

        Both are None for a file that is not there, which is an answer; a file that
        could not be looked at is not the same thing.
        """
        try:
            if not os.path.isfile(path):
                # isfile() is also False when a folder on the way may not be entered.
                try:
                    os.stat(path)
                except (FileNotFoundError, NotADirectoryError):
                    pass
                return None, None
            if not self._inside_etc(path):
                logger.warning("Skipped %s: it links outside etc/", path)
                return None, "it links outside etc/"
            with io.open(path, encoding="utf-8", errors="replace") as handle:
                # Read one character past the limit rather than trusting
                # the size checked earlier: the file may have grown.
                text = handle.read(conf_core.MAX_FILE_CHARS + 1)
        except (IOError, OSError) as error:
            logger.info("Could not read %s: %s", path, error)
            return None, "it could not be opened"
        if len(text) > conf_core.MAX_FILE_CHARS:
            logger.warning("Skipped %s: longer than %d characters", path, conf_core.MAX_FILE_CHARS)
            return None, "it is longer than %d characters" % conf_core.MAX_FILE_CHARS
        return text, None

    def read_own_layers(self, conf, app, user=None, must_read=None):
        """{layer: text} for one object's own files: default, local and user.

        ``app`` and ``user`` come from the request, so they are never put in
        a path as given: they must equal an entry listed in etc/apps (or be
        "system") and etc/users. The conf name is one the code chose.

        ``must_read`` names a layer that was just written: when its file, or the
        list of apps or users it is found by, cannot be read, that is a GatewayError
        and not a file without the setting. A file that is missing is left out.
        """
        if not conf_core.CONF_NAME_RE.match(conf):
            return {}
        folders = []
        if app == conf_core.SYSTEM:
            system = os.path.join(self._etc, "system")
            folders = [("default", os.path.join(system, "default")), ("local", os.path.join(system, "local"))]
        else:
            if must_read and not self._apps():
                # Never really empty: this app is in it.
                raise core.GatewayError("the folder etc/apps could not be listed", status=500)
            if app not in self._apps():
                return {}
            folders = [("default", os.path.join(self._etc, "apps", app, "default")),
                       ("local", os.path.join(self._etc, "apps", app, "local"))]
            if user:
                try:
                    users = os.listdir(os.path.join(self._etc, "users"))
                except OSError:
                    if must_read == "user":
                        raise core.GatewayError("the folder etc/users could not be listed", status=500)
                    users = []
                if user in users:
                    folders.append(("user", os.path.join(self._etc, "users", user, app, "local")))
        files = {}
        for layer, folder in folders:
            text, why = self._read_or_why(os.path.join(folder, conf + ".conf"))
            if why and layer == must_read:
                raise core.GatewayError(why, status=500)
            if text is not None:
                files[layer] = text
        return files

    def read_local(self, conf, app):
        """The text of <app>/local/<conf>.conf (etc/system/local for "system"), or None.

        The same checks as read_own_layers: the conf name must match the strict
        pattern, and the app must equal an entry listed in etc/apps (or be
        "system"), so nothing from the caller reaches a path.
        """
        if not conf_core.CONF_NAME_RE.match(conf):
            return None
        if app == conf_core.SYSTEM:
            folder = os.path.join(self._etc, "system", "local")
        elif app in self._apps():
            folder = os.path.join(self._etc, "apps", app, "local")
        else:
            return None
        return self._read(os.path.join(folder, conf + ".conf"))

    def _object_roots(self, app, user):
        """[(layer, folder)] holding an object's own files: default, local and the owner's local.

        ``app`` and ``user`` come from the request: each must equal a listing
        entry (etc/apps, or "system"; etc/users and the user's own app folder),
        so nothing from the caller reaches a path as given.
        """
        if app == conf_core.SYSTEM:
            system = os.path.join(self._etc, "system")
            return [("default", os.path.join(system, "default")), ("local", os.path.join(system, "local"))]
        if app not in self._apps():
            return []
        roots = [("default", os.path.join(self._etc, "apps", app, "default")),
                 ("local", os.path.join(self._etc, "apps", app, "local"))]
        if user:
            home = self._user_folder(app, user)
            if home is None:
                return []
            roots.append(("user", os.path.join(home, "local")))
        return roots

    def _user_folder(self, app, user):
        """etc/users/<user>/<app>, or None unless both names are listed there."""
        try:
            if user not in os.listdir(os.path.join(self._etc, "users")):
                return None
            if app not in os.listdir(os.path.join(self._etc, "users", user)):
                return None
        except OSError:
            return None
        return os.path.join(self._etc, "users", user, app)

    def _read_listed(self, folder, filename):
        """The bytes of ``filename`` in ``folder``, or None; a 413 when it is over the cap.

        The name must equal an entry of the folder's listing, so ``../x``,
        ``a/b`` and NUL can never reach a path. Links are skipped. One byte
        past what is left of the budget is read, so a file that grew since it
        was listed cannot slip through; and a file over the budget raises:
        returning None would be reported as "not found".
        """
        try:
            if filename not in os.listdir(folder):
                return None
            path = os.path.join(folder, filename)
            if os.path.islink(path) or not os.path.isfile(path) or not self._inside_etc(path):
                return None
            left = export_core.MAX_EXPORT_BYTES - self._served
            with io.open(path, "rb") as handle:
                data = handle.read(max(left, 0) + 1)
        except (IOError, OSError) as error:
            logger.info("Could not read %s: %s", folder, error)
            return None
        self._served += len(data)
        if self._served > export_core.MAX_EXPORT_BYTES:
            raise core.GatewayError("The selected files are over the %s an export may hold."
                                    % core.megabytes(export_core.MAX_EXPORT_BYTES), status=413)
        return data

    def read_object_file(self, app, user, kind, filename):
        """{layer: bytes} of one object's file (a dashboard's XML, a data model's JSON)."""
        parts = OBJECT_KINDS.get(kind)
        if parts is None:
            return {}
        found = {}
        for layer, root in self._object_roots(app, user):
            data = self._read_listed(os.path.join(root, *parts), filename)
            if data is not None:
                found[layer] = data
        return found

    def read_lookup_file(self, app, user, name):
        """The bytes of a lookup table file from the app's lookups folder (the owner's if private), or None."""
        if app == conf_core.SYSTEM:
            return None
        if user:
            home = self._user_folder(app, user)
            folder = os.path.join(home, "lookups") if home else None
        else:
            folder = os.path.join(self._etc, "apps", app, "lookups") if app in self._apps() else None
        return self._read_listed(folder, name) if folder else None

    def read_own_meta(self, app, user):
        """{layer: text} of the .meta files that can hold an object's permissions."""
        if app == conf_core.SYSTEM:
            folders = [("default", os.path.join(self._etc, "system", "metadata")),
                       ("local", os.path.join(self._etc, "system", "metadata"))]
        elif app in self._apps():
            folders = [("default", os.path.join(self._etc, "apps", app, "metadata")),
                       ("local", os.path.join(self._etc, "apps", app, "metadata"))]
            if user:
                home = self._user_folder(app, user)
                if home:
                    folders.append(("user", os.path.join(home, "metadata")))
        else:
            return {}
        texts = {}
        for layer, folder in folders:
            text = self._read(os.path.join(folder, "default.meta" if layer == "default" else "local.meta"))
            if text is not None:
                texts[layer] = text
        return texts

    def read_conf(self, conf):
        files = {}
        total = 0
        for app, layer, folder in self._layers():
            text = self._read(os.path.join(folder, conf + ".conf"))
            if text is None:
                continue
            total += len(text)
            if total > conf_core.MAX_TOTAL_CHARS:
                raise core.EasyAdminError("%s.conf is too large across all apps to show (over %d MB)."
                                          % (conf, conf_core.MAX_TOTAL_CHARS // (1024 * 1024)), status=413)
            files[(app, layer)] = text
        return files


class ConfHandler(PersistentServerConnectionApplication):
    """GET lists the conf files, or one conf file's settings with their sources."""

    def __init__(self, command_line, command_arg):
        PersistentServerConnectionApplication.__init__(self)
        roles_rest._configure_logging()

    def handle(self, in_string):
        try:
            if isinstance(in_string, bytes):
                in_string = in_string.decode("utf-8", "replace")
            request = json.loads(in_string)
            session = request.get("session") or {}
            query = core.query_dict(request.get("query"))
            gateway = roles_rest.SplunkdGateway(session.get("authtoken"))
            # Only the capabilities are needed.
            context = {"capabilities": gateway.caller_capabilities()}
            context["user"] = session.get("user") or "unknown"
            status, payload = conf_core.handle_request(
                request.get("method"), query, ConfFileReader(os.environ["SPLUNK_HOME"]), context)
        except core.GatewayError as error:
            status, payload = error.status, core.error_payload(str(error))
        except Exception:  # pylint: disable=broad-except
            logger.exception("Unhandled error in configuration precedence endpoint")
            status, payload = 500, core.error_payload(
                "Easy Admin hit an unexpected error. See easyadmin.log on the search head.")
        return {
            "status": status,
            "payload": json.dumps(payload),
            "headers": {"Content-Type": "application/json"},
        }
