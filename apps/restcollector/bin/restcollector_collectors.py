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

"""Collectors in splunkd, through the vendored Splunk SDK, and each one's
last-run record on disk.

A collector is a ``restcollector://<name>`` input stanza. Every call is made
with the signed-in user's own session key, so splunkd decides what the caller
may see and change. A collector is read and acted on in the app that holds it
(its own ``acl.app``), never in the namespace asked for: a read in the
wildcard namespace can return an object from any app.

An error from the SDK is never passed on (its text holds splunkd's message and
can hold the request path): it becomes ``CollectorStoreError`` with the HTTP
status only.
"""

import os
import urllib.parse

from splunklib import binding, client

import restcollector_accounts as accounts
import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_secrets as secrets
from restcollector_collectorscore import CollectorStoreError

KIND = "restcollector"
STANZA_PREFIX = KIND + "://"
PATH_KIND = "data/inputs/" + KIND
PATH_INPUTS_CONF = "configs/conf-inputs"


def _quoted(text):
    # One path segment whatever the text holds; the SDK would turn a space into +.
    return binding.UrlEncoded(urllib.parse.quote(text, safe=""), skip_encode=True)


def _is_disabled(content):
    value = content.get("disabled")
    return str(value).strip().lower() in ("1", "true", "t", "yes")


def _entry(name, app, content, entity=None):
    return {"name": name, "app": app or "", "disabled": _is_disabled(content),
            "content": content, "_entity": entity}


class Collectors(object):
    """all / read / enable / disable / delete / clone / caller, as
    ``collectorscore.handle_request`` needs them."""

    def __init__(self, service_all, statuses, service_in):
        self._all = service_all
        self._statuses = statuses
        self._service_in = service_in  # app -> a Service in owner nobody, that app

    def _call(self, action):
        del self._statuses[:]
        try:
            return action()
        except CollectorStoreError:
            raise
        except binding.HTTPError as exc:
            raise CollectorStoreError(exc.status) from None
        except Exception:
            # A malformed answer raises a varied set (ValueError, KeyError,
            # TypeError, ParseError in the SDK) and the connection OSError or ssl
            # errors; none may carry its text out. The last status splunkd gave,
            # when it was an error, is still worth saying.
            failed = [status for status in self._statuses if status >= 400]
            raise CollectorStoreError(failed[-1] if failed else 0) from None

    def all(self):
        """Every collector the caller can see, in any app, disabled ones included."""
        def read():
            found = []
            for entity in client.Inputs(self._all).list(KIND, count=0):
                found.append(_entry(entity.name, entity.access.app, dict(entity.content), entity))
            return found
        return self._call(read)

    def read(self, name):
        """One collector by its full name, or ``None`` when there is none. Two
        apps holding a collector of the same name is an error the caller is told
        about (``ambiguous``), never a guess."""
        def get():
            path = binding.UrlEncoded(PATH_KIND + "/", skip_encode=True) + _quoted(name)
            try:
                # The constructor reads the entity (one GET), in the wildcard namespace;
                # its state then names the app it lives in.
                entity = client.Input(self._all, path, KIND)
            except binding.HTTPError as exc:
                if exc.status == 404:
                    return None
                raise
            except client.AmbiguousReferenceException:
                error = CollectorStoreError(409)
                error.ambiguous = True
                raise error from None
            return _entry(name, entity.access.app, dict(entity.content), entity)
        return self._call(get)

    def enable(self, entry):
        self._call(lambda: entry["_entity"].enable())

    def disable(self, entry):
        self._call(lambda: entry["_entity"].disable())

    def delete(self, entry):
        def remove():
            try:
                entry["_entity"].delete()
            except binding.HTTPError as exc:
                if exc.status != 404:
                    raise
        self._call(remove)

    def clone(self, source, new, settings):
        """Create ``new`` with ``settings`` in the source's own app, **disabled**,
        in the one conf write that creates it, so the copy can never run before
        anyone has looked at it (a copy that ran at once would index the same
        data twice into the same index). Owner ``nobody`` (shared in the app),
        as an input created from Splunk Web.

        A splunkd that refuses a stanza of a modular input in the conf endpoint
        (400, 404 or 405) gets the SDK's input create instead, followed at once
        by a disable: the copy is then enabled for the moment between the two
        calls when the input's own defaults enable it. A disable that fails
        deletes the copy again and the clone fails.
        Returns the new collector as ``read`` would show it."""
        app = source["app"] or auth_core.APP
        stanza = STANZA_PREFIX + new

        def create():
            conf = client.ConfigurationFile(self._service_in(app), PATH_INPUTS_CONF,
                                            state={"title": "inputs"})
            # A plain POST, not ConfigurationFile.create: that reads the answer back
            # as an entity, and a read that fails after the write would report an error
            # for a copy that exists.
            conf.post(name=stanza, disabled="1", **settings)

        def create_then_disable():
            created = client.Inputs(self._service_in(app)).create(new, KIND, **settings)
            try:
                created.disable()
            except Exception:
                # A copy left enabled would run and index the source's data a second time, so
                # it is removed and the clone reported as failed with the disable's status.
                try:
                    created.delete()
                except Exception:  # noqa: BLE001 - the disable's failure is the one to report
                    pass
                raise

        try:
            self._call(create)
        except CollectorStoreError as error:
            if error.status not in (400, 404, 405):
                raise
            self._call(create_then_disable)
        content = dict(settings)
        content["disabled"] = "1"
        return _entry(new, app, content)

    def caller(self):
        """``{"roles": [...], "capabilities": [...]}`` of the signed-in caller."""
        return self._call(lambda: accounts.current_context(self._all))


def make_collectors(server_uri, session_key, transport=None):
    """A ``Collectors`` using ``session_key``; refuses anything but an https
    management URL (so the session key goes to splunkd and nowhere else)."""
    statuses = []
    service_all = secrets.make_service(server_uri, session_key, CollectorStoreError, transport,
                                       statuses, owner="-", app="-")

    def service_in(app):
        return secrets.make_service(server_uri, session_key, CollectorStoreError, transport,
                                    statuses, owner="nobody", app=app)
    return Collectors(service_all, statuses, service_in)


class LastRuns(object):
    """The last-run records the input writes beside its checkpoints.

    A collector's name becomes a file only through ``core.status_name`` (a hash),
    and a record is read up to ``MAX_LAST_RUN_BYTES`` only. The caller passes
    names its own listing returned."""

    def __init__(self, directory):
        self._directory = directory

    def _path(self, name):
        return os.path.join(self._directory, core.status_name(STANZA_PREFIX + name))

    def read(self, name):
        """The record's text, or ``None`` when there is none (or it is too big
        or unreadable)."""
        try:
            with open(self._path(name), "r", encoding="utf-8") as handle:
                text = handle.read(core.MAX_LAST_RUN_BYTES + 1)
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        return text if len(text) <= core.MAX_LAST_RUN_BYTES else None

    def delete(self, name):
        """Remove the record; one that is already gone is fine."""
        try:
            os.remove(self._path(name))
        except FileNotFoundError:
            pass
