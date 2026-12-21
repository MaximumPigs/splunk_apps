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

"""The KV store behind saved state, through the vendored Splunk SDK.

One collection, ``restcollector_state``, in this app's namespace, reached with
the caller's own session key (the input's, or the signed-in user's for the REST
endpoint). Every record is read by its ``_key`` (a hash), never by listing, and
the one query the endpoint needs is built with ``json.dumps`` from a name that
``restcollector_statecore`` has checked.

An error from the SDK is never passed on (its text holds splunkd's message and
can hold the request path): it becomes ``StateStoreError`` with the HTTP status
only, and a 404 is kept apart from a failed store.
"""

import json
import os
import urllib.parse

from splunklib import binding, client

import restcollector_core as core
import restcollector_secrets as secrets
import restcollector_statecore as statecore
from restcollector_auth_core import APP
from restcollector_statecore import StateStoreError

COLLECTION = "restcollector_state"
INPUT_KIND = "restcollector"
_MISSING = object()


class _Collection(object):
    """What ``KVStoreCollectionData`` reads from a collection, without the GET
    of the collection's configuration that ``service.kvstore[name]`` costs."""

    def __init__(self, service, name):
        self.service = service
        self.name = name

    def _proper_namespace(self):
        return "nobody", APP, None


STATE_SETTINGS = ("state_tracking", "state_update_expression", "state_merge_expression")


def _truthy(value):
    """splunkd's flags come as a boolean or as text; only a clear yes counts."""
    return value is True or (isinstance(value, str) and value.strip().lower() in ("1", "true"))


def _quoted(text):
    # One path segment whatever the text holds; the SDK would turn a space into +.
    return binding.UrlEncoded(urllib.parse.quote(text, safe=""), skip_encode=True)


class Store(object):
    """find / query / save / delete / collector / caller, as ``statecore.handle_request``
    and the input need them."""

    def __init__(self, service, statuses):
        self._service = service
        self._statuses = statuses
        self._data = client.KVStoreCollectionData(_Collection(service, COLLECTION))

    def _call(self, action):
        del self._statuses[:]
        try:
            return action()
        except StateStoreError:
            raise
        except binding.HTTPError as exc:
            raise StateStoreError(exc.status) from None
        except Exception:
            # A malformed answer raises a varied set (ValueError, KeyError,
            # TypeError, ParseError) and the connection OSError or ssl errors;
            # none may carry its text out.
            raise StateStoreError(0) from None

    def find(self, key):
        """The record with this ``_key``, or ``None`` when there is none.

        Raises ``StateStoreError(404)`` when the collection itself is missing
        (an install not yet followed by a restart).
        """
        def read():
            try:
                return self._data.query_by_id(key)
            except binding.HTTPError as exc:
                if exc.status == 404:
                    return _MISSING
                raise
        document = self._call(read)
        if document is _MISSING:
            # A 404 can also mean the collection is not registered. Taken as "no
            # state yet", a run would collect its whole window, fail to save,
            # leave the range where it was and so index the same records again
            # on every run until the restart. Checked only on a 404, so a
            # record that exists costs one request.
            if not self._call(lambda: COLLECTION in self._service.kvstore):
                raise StateStoreError(404)
            return None
        if not isinstance(document, dict):
            raise StateStoreError(0)
        return document

    def query(self, collector, skip, limit):
        documents = self._call(lambda: self._data.query(
            query={"collector": collector}, sort="item", skip=skip, limit=limit))
        if not isinstance(documents, list) or not all(isinstance(d, dict) for d in documents):
            raise StateStoreError(0)
        return documents

    def save(self, document):
        """Insert or replace the record: one request."""
        self._call(lambda: self._data.batch_save(document))

    def delete(self, key):
        def remove():
            try:
                self._data.delete_by_id(key)
            except binding.HTTPError as exc:
                if exc.status != 404:
                    raise
        self._call(remove)

    def collector(self, name):
        """What the endpoint needs to know of the collector, or ``None`` when it does not
        exist: ``discover`` (it keeps state per item), ``can_write`` (the caller may change its
        input: splunkd's own answer for their session), ``disabled`` and ``settings`` (only the
        three state settings, as text).

        Collectors live in whatever app saved them, so the wildcard namespace
        is used; the SDK has no call for one input of a kind across apps.
        """
        def read():
            try:
                response = self._service.get(
                    binding.UrlEncoded("data/inputs/%s/" % INPUT_KIND, skip_encode=True) + _quoted(name),
                    owner="-", app="-", output_mode="json", count=1)
            except binding.HTTPError as exc:
                if exc.status == 404:
                    return None
                raise
            entries = json.loads(response.body.read().decode("utf-8")).get("entry") or []
            if not entries:
                return None
            entry = entries[0]
            if not isinstance(entry, dict):
                raise StateStoreError(0)
            content = entry.get("content")
            content = content if isinstance(content, dict) else {}
            acl = entry.get("acl")
            acl = acl if isinstance(acl, dict) else {}
            discover = content.get("discover_type")
            discover = discover.strip().lower() if isinstance(discover, str) else ""
            return {"discover": (discover or "none") != "none",
                    "can_write": _truthy(acl.get("can_write")),
                    "disabled": _truthy(content.get("disabled")),
                    "settings": {key: content.get(key) if isinstance(content.get(key), str) else ""
                                 for key in STATE_SETTINGS}}
        return self._call(read)

    def caller(self):
        """The signed-in caller's ``{"roles": [...], "capabilities": [...]}`` from
        ``authentication/current-context``, read with their own session."""
        def read():
            response = self._service.get("/services/authentication/current-context",
                                         output_mode="json")
            entries = json.loads(response.body.read().decode("utf-8")).get("entry") or []
            content = (entries[0].get("content") if entries else None) or {}
            return {"roles": content.get("roles") or [],
                    "capabilities": content.get("capabilities") or []}
        return self._call(read)


def process_alive(pid):
    """False when no process has this id, None when that cannot be told. On Windows
    ``os.kill`` ends the process, so it is never used there."""
    if os.name == "nt":
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return None
    return True


class RunMarkers(object):
    """Whether a collector's run is going now, from the marker the input leaves in its
    checkpoint directory. Only the Splunk instance that runs the input can see it. A
    collector's name becomes a file only through ``core.running_name`` (a hash)."""

    def __init__(self, directory, alive=process_alive):
        self._directory = directory
        self._alive = alive

    def running(self, collector, now):
        path = os.path.join(self._directory, core.running_name(statecore.stanza_of(collector)))
        try:
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read(core.MAX_RUNNING_BYTES + 1)
        except (OSError, UnicodeDecodeError, ValueError):
            return False
        return core.decode_running(text, now, self._alive)


def make_store(server_uri, session_key, transport=None):
    """A ``Store`` using ``session_key``; refuses anything but an https
    management URL (so the session key goes to splunkd and nowhere else)."""
    parts = urllib.parse.urlsplit(server_uri or "")
    try:
        port = parts.port
    except ValueError:
        raise StateStoreError(0) from None
    if parts.scheme != "https" or not parts.hostname or not session_key or port == 0:
        raise StateStoreError(0)
    statuses = []
    service = client.Service(
        scheme="https", host=parts.hostname, port=port or 8089, token=session_key,
        owner="nobody", app=APP,
        handler=secrets.refuse_redirects(transport or secrets.make_transport(parts.hostname),
                                         statuses, StateStoreError))
    return Store(service, statuses)
