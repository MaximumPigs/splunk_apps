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

"""Pure logic behind the App management page: no Splunk imports.

The page shows every app with the knowledge objects it holds, and lets an
administrator move objects between apps, change their sharing, owner and
permissions, or delete them, all staged and applied at once. It also changes
an app's own permissions (its read and write roles and whether its
config-file-only settings are shared with all apps), as Apps > Manage Apps >
Permissions does.

What splunkd allows for an object is read from the object itself, never
assumed per type. Observed on 10.6.1 and pinned by tests/live/easyadmin/
test_easyadmin_apps_live.py: an object that exists in an app's default/
folder has no ``move`` or ``remove`` link, and splunkd refuses to move it
("cannot be deleted and thus it cannot be moved"). Such objects are shown
locked: they can be re-permissioned (splunkd writes local.meta) but not moved
or deleted, which keeps every write within the REST API and so within what
Splunk Cloud permits.

Must remain valid on Python 3.9 as well as 3.13.
"""

import json
import logging
import re
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

try:  # Python 3
    from urllib.parse import parse_qs, unquote
except ImportError:  # pragma: no cover - Splunk no longer ships Python 2
    from urllib import unquote
    from urlparse import parse_qs

import easyadmin_conf_core as conf_core
import easyadmin_export_core as export_core
from easyadmin_core import (MAX_REQUEST_BYTES, EasyAdminError, GatewayError, as_list, as_text,
                            check_request_size, error_payload, path_part,
                            refuse_unencodable, request_size)

logger = logging.getLogger("easyadmin")

# Every kind of knowledge object the page lists, in the order its legend shows
# them. ``endpoint`` is the splunkd collection under /servicesNS/<user>/<app>/.
# ``copy`` says how a copy is made in another app, ``clone`` whether the object
# can also be cloned in its own app. ``copy`` is one of (all observed on 10.6.1):
# - "fields" posts the object's writable fields (from its "fields" list) to
#   the same endpoint in the target app;
# - "props" builds the create arguments of a props-based object from what
#   splunkd reports (props_copy_args). The listing's fields are not the create
#   fields (a field extraction lists type "Inline" and the create wants EXTRACT
#   or REPORT; aliases and output fields carry an index the create refuses),
#   which is why the first attempt (1.4.0) failed. Posted with the create's own
#   names, the write lands in the target app's local props.conf;
# - "tags" builds ``tag.<n>`` arguments (tag_copy_args). It lands in the target
#   app's tags.conf only when no tag for the same field=value is visible from
#   there: otherwise splunkd answers 200 and writes nothing, so a tag shared
#   with all apps cannot be copied (copy_block);
# - "lookupfile" stages the file in splunkd's lookup_tmp folder and posts its
#   path, the only route splunkd accepts (AppsGateway.copy_lookup_file).
# None means it cannot be copied: an alert action is a stanza plus a script in
# its app's bin folder, which an app cannot copy, and splunkd merges alert
# actions by name across apps (the owner's decision on #147: move only).
# A clone keeps the type's name rule (``<name>_clone1``), which only holds for
# the "fields" types: it would change a tag's value, a props object's class or
# a lookup file's extension.
# ``toggle`` says whether the type may be disabled and enabled, through
# splunkd's own ``<object>/disable`` and ``<object>/enable`` actions (observed
# on 10.6.1). A link alone is not trusted: data models list ``disable`` and
# answer both calls with HTTP 400 "This handler does not support the
# enable/disable action", and the props types, lookup table files and alert
# actions list neither. Navigation menus and prebuilt panels were not tried
# on a local object, so they stay off until a live test shows it works.
# Posting ``disabled=`` to the object itself is never used: it needs every
# required argument, and on a lookup definition it answered 404 and rewrote
# the stanza with only ``disabled = 1``, destroying the definition.
# ``common`` marks what users create day to day (reports, dashboards, lookups,
# macros...): the page shows those types at first and leaves the
# administrator's ones (navigation, panels, time ranges...) to be added.
# admin/directory was not used: on 10.6.1 it omits lookup table files, data
# models and calculated fields (75 of them on the dev target).
TYPES = OrderedDict((t["id"], t) for t in (
    {"id": "savedsearch", "label": "Report or alert", "endpoint": "saved/searches", "common": True, "copy": "fields", "clone": True, "toggle": True},
    {"id": "view", "label": "Dashboard", "endpoint": "data/ui/views", "common": True, "copy": "fields", "clone": True, "toggle": True},
    {"id": "nav", "label": "Navigation menu", "endpoint": "data/ui/nav", "common": False, "copy": "fields", "clone": False, "toggle": False},
    {"id": "panel", "label": "Prebuilt panel", "endpoint": "data/ui/panels", "common": False, "copy": "fields", "clone": True, "toggle": False},
    {"id": "macro", "label": "Search macro", "endpoint": "admin/macros", "common": True, "copy": "fields", "clone": True, "toggle": True},
    {"id": "eventtype", "label": "Event type", "endpoint": "saved/eventtypes", "common": True, "copy": "fields", "clone": True, "toggle": True},
    {"id": "tag", "label": "Tag", "endpoint": "saved/fvtags", "common": True, "copy": "tags", "clone": False, "toggle": True},
    {"id": "extraction", "label": "Field extraction", "endpoint": "data/props/extractions", "common": True, "copy": "props", "clone": False, "toggle": False},
    {"id": "fieldalias", "label": "Field alias", "endpoint": "data/props/fieldaliases", "common": True, "copy": "props", "clone": False, "toggle": False},
    {"id": "calcfield", "label": "Calculated field", "endpoint": "data/props/calcfields", "common": True, "copy": "props", "clone": False, "toggle": False},
    {"id": "autolookup", "label": "Automatic lookup", "endpoint": "data/props/lookups", "common": True, "copy": "props", "clone": False, "toggle": False},
    {"id": "sourcetyperename", "label": "Source type renaming",
     "endpoint": "data/props/sourcetype-rename", "common": False, "copy": "props", "clone": False, "toggle": False},
    {"id": "transform", "label": "Field transformation", "endpoint": "data/transforms/extractions", "common": False, "copy": "fields", "clone": True, "toggle": True},
    {"id": "lookupdef", "label": "Lookup definition", "endpoint": "data/transforms/lookups", "common": True, "copy": "fields", "clone": True, "toggle": True},
    {"id": "lookupfile", "label": "Lookup table file", "endpoint": "data/lookup-table-files", "common": True, "copy": "lookupfile", "clone": False, "toggle": False},
    {"id": "workflow", "label": "Workflow action", "endpoint": "data/ui/workflow-actions", "common": True, "copy": "fields", "clone": True, "toggle": True},
    {"id": "timerange", "label": "Time range", "endpoint": "data/ui/times", "common": False, "copy": "fields", "clone": True, "toggle": True},
    {"id": "datamodel", "label": "Data model", "endpoint": "datamodel/model", "common": True, "copy": "fields", "clone": True, "toggle": False},
    {"id": "collection", "label": "KV store collection", "endpoint": "storage/collections/config", "common": False, "copy": "fields", "clone": True, "toggle": True},
    {"id": "alertaction", "label": "Alert action", "endpoint": "data/ui/alerts", "common": False, "copy": None, "clone": False, "toggle": False},
))

SHARING = ("user", "app", "global")

# Apps Splunk marks as its own (core=1) that are still where most users keep
# their knowledge objects, so they are shown with the installed apps rather
# than behind "Show Splunk's built-in apps".
USER_FACING_APPS = ("search", "SplunkEnterpriseSecuritySuite")

# Objects in $SPLUNK_HOME/etc/system report this as their app. It is not an
# app directory, so nothing can be moved into it.
SYSTEM_APP = "system"

# Bounds on one apply request, so a malformed or hostile body cannot make the
# handler issue an unbounded number of splunkd calls.
MAX_CHANGES = 2000

# The whole POST body of one Apply, in UTF-8 bytes. The per-value and
# per-object limits alone allow 200 settings x 64 KB x 2000 objects (the
# security review on #39), and neither Splunk Web nor splunkd stops that: a
# probe passed bodies of 64 MB through Splunk Web to this handler, and
# splunkd's own max_content_length is 2 GB. So the app sets its own cap. The
# page mirrors it (easyadmin_apps.js) and refuses at staging; this is the
# backstop. A 2000-object bulk permission change is about 6 MB. The value
# lives in easyadmin_core, shared with the role page.
MAX_NAME_LENGTH = 1024
MAX_ROLES = 500

# Longest single setting shown in the details panel. A dashboard's XML can be
# hundreds of kilobytes; the panel is for reading settings, not the source.
MAX_DETAIL_VALUE = 4000

# App directory names: what Splunk's own "Create app" form accepts.
APP_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*$")
CONTROL_RE = re.compile(u"[\u0000-\u001f\u007f]")

# Creating an app. Limits on one request, as for changes. The label rule is
# from Splunk's REST reference (5 to 80 characters, not starting "Splunk for").
MAX_NEW_APPS = 20
MAX_APP_NAME = 100
LABEL_MIN = 5
LABEL_MAX = 80
MAX_APP_TEXT = 1024
MAX_VERSION = 64
# The only template offered (the owner's choice); the client cannot pick one.
APP_TEMPLATE = "barebones"
DEFAULT_APP_VERSION = "1.0.0"
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.\-+]*$")
# The keys a new app may carry. Anything else is refused, above all
# ``filename``, ``update`` and ``explicit_appname``: apps/local uses those to
# install a package from a path or a URL, which this page must never do.
NEW_APP_KEYS = ("name", "label", "visible", "description", "author", "version")
# What splunkd names in its 403 for apps/local (observed on 10.6.1): either
# capability allows a create.
CREATE_APP_CAPS = ("admin_all_objects", "edit_local_apps")

# Changing an app's own permissions. An app cannot be private (splunkd reports
# can_share_user 0 for it), so "user" is not offered. One entry per app, so the
# cap is the number of apps a request could name.
APP_SHARING = ("app", "global")
MAX_APP_ACLS = 500
APP_ACL_KEYS = ("app", "sharing", "read", "write")


def _is_true(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "t", "yes")


def namespace_of(entry_id):
    """The user and app parts of an entry's id URL, or (None, None).

    ``https://host:8089/servicesNS/admin/search/admin/macros/x`` gives
    ``("admin", "search")``. A private object lives in its owner's namespace
    and a shared one in ``nobody``'s; the id is the one place that says which,
    and the object can only be addressed (moved, re-permissioned, deleted)
    through that namespace.
    """
    marker = "/servicesNS/"
    text = entry_id or ""
    at = text.find(marker)
    if at < 0:
        return None, None
    parts = text[at + len(marker):].split("/")
    if len(parts) < 2:
        return None, None
    return unquote(parts[0]), unquote(parts[1])


def object_key(type_id, ns, app, name):
    """One string per object, for the page's maps. NUL cannot occur in a name."""
    return u"\u0000".join((type_id, ns, app, name))


def object_path(type_id, ns, app, name):
    """The splunkd path of one object. Every part is quoted, ``safe=""``."""
    return "/servicesNS/%s/%s/%s/%s" % (path_part(ns), path_part(app),
                                        TYPES[type_id]["endpoint"], path_part(name))


def copy_block(type_id, sharing):
    """Why an object cannot be copied to another app: None, "alertaction" or "global_tag".

    A tag shared with all apps is visible from every app, and splunkd answers
    a create in another app with 200 without writing it (observed on 10.6.1,
    lesson splunkd-props-tags-copy-unreliable). That depends on the object's
    sharing, so it is decided per object, not per type.
    """
    if TYPES[type_id]["copy"] is None:
        return "alertaction"
    if type_id == "tag" and sharing == "global":
        return "global_tag"
    return None


def toggle_block(type_id, links, acl):
    """Why an object cannot be disabled or enabled: None, "type", "not_offered" or "no_write".

    Decided per object: the type allows it, splunkd lists the action in this
    object's links (a shipped dashboard has none, a new one does) and the
    caller may write it. Links alone are not enough (see TYPES).
    """
    if not TYPES[type_id]["toggle"]:
        return "type"
    if "disable" not in links and "enable" not in links:
        return "not_offered"
    if not _is_true((acl or {}).get("can_write", False)):
        return "no_write"
    return None


def build_object(type_id, entry):
    """Normalise one REST entry (name, id, acl, links, content) for the page."""
    acl = entry.get("acl") or {}
    links = entry.get("links") or {}
    perms = acl.get("perms") or {}
    sharing = as_text(acl.get("sharing")) or "app"
    owner = as_text(acl.get("owner")) or "nobody"
    ns, path_app = namespace_of(entry.get("id"))
    app = as_text(acl.get("app")) or path_app or ""
    if not ns:
        ns = owner if sharing == "user" else "nobody"
    content = entry.get("content") or {}
    name = as_text(entry.get("name"))
    return {
        "key": object_key(type_id, ns, app, name),
        "type": type_id,
        "name": name,
        "app": app,
        "ns": ns,
        "owner": owner,
        "sharing": sharing,
        "read": as_list(perms.get("read")),
        "write": as_list(perms.get("write")),
        # Read from splunkd for this very object: the link for the action and
        # its acl.removable flag. Links alone are not enough: a saved search
        # in an app's default folder still lists "move" and "remove", but has
        # removable 0, and splunkd refuses the move ("cannot be deleted and
        # thus it cannot be moved"; observed on 10.6.1). Other types drop the
        # links as well.
        "movable": "move" in links and _is_true(acl.get("removable", True)),
        "copyable": copy_block(type_id, sharing) is None,
        # Why it cannot be copied (None when it can): the page words the reason.
        "copy_reason": copy_block(type_id, sharing),
        "cloneable": TYPES[type_id]["clone"],
        # Whether Disable / Enable can be staged, and if not why ("type",
        # "not_offered" or "no_write"): the page words the reason.
        "toggleable": toggle_block(type_id, links, acl) is None,
        "toggle_reason": toggle_block(type_id, links, acl),
        "removable": "remove" in links and _is_true(acl.get("removable", True)),
        "can_change_perms": _is_true(acl.get("can_change_perms")),
        "can_share_global": _is_true(acl.get("can_share_global", True)),
        "can_share_app": _is_true(acl.get("can_share_app", True)),
        "disabled": _is_true(content.get("disabled", False)),
        # Set by mark_local_changes for callers who may read the files.
        "local_file": None,
    }


# etc/system and an app splunkd did not list have no acl of their own to change.
NO_APP_ACL = {"sharing": "app", "owner": "nobody", "read": [], "write": [], "can_change_perms": False,
              "can_share_app": False, "can_share_global": False}


def build_app(entry):
    content = entry.get("content") or {}
    acl = entry.get("acl") or {}
    perms = acl.get("perms") or {}
    name = as_text(entry.get("name"))
    return {
        "name": name,
        "label": as_text(content.get("label")) or name,
        # core=1 marks the apps Splunk ships (search, launcher, splunk_*...).
        "builtin": _is_true(content.get("core", False)) and name not in USER_FACING_APPS,
        "visible": _is_true(content.get("visible", True)),
        "disabled": _is_true(content.get("disabled", False)),
        "version": as_text(content.get("version")),
        # Pre-fill a clone's form; capped here so a huge value cannot bloat the model.
        "description": as_text(content.get("description"))[:MAX_APP_TEXT],
        "author": as_text(content.get("author"))[:MAX_APP_TEXT],
        "target": True,
        # The app's own permissions (eai:acl of apps/local). Without an acl
        # splunkd has not said the caller may change it, so it is not offered.
        "sharing": as_text(acl.get("sharing")) or "app",
        "owner": as_text(acl.get("owner")) or "nobody",
        "read": as_list(perms.get("read")),
        "write": as_list(perms.get("write")),
        "can_change_perms": _is_true(acl.get("can_change_perms", False)),
        "can_share_app": _is_true(acl.get("can_share_app", True)),
        "can_share_global": _is_true(acl.get("can_share_global", True)),
    }


def _system_app():
    return {"name": SYSTEM_APP, "label": "System (etc/system)", "builtin": True,
            "visible": False, "disabled": False, "version": "", "target": False, **NO_APP_ACL}


def _missing_app(name):
    # An object reports an app that apps/local did not list (for example one
    # the user cannot see). Show it so its objects are not hidden, but do not
    # offer it as a destination.
    return {"name": name, "label": name, "builtin": False, "visible": False,
            "disabled": False, "version": "", "target": False, **NO_APP_ACL}


def build_model(app_entries, objects_by_type, failures, roles, users, context, users_complete=False):
    """The document the page renders.

    ``objects_by_type`` maps a type id to its REST entries; ``failures`` maps a
    type id to the reason it could not be listed (usually a missing
    capability), which the page shows rather than silently omitting the type.
    """
    apps = OrderedDict()
    for entry in app_entries:
        app = build_app(entry)
        if app["name"]:
            apps[app["name"]] = app
    objects = []
    for type_id in TYPES:
        for entry in objects_by_type.get(type_id) or []:
            item = build_object(type_id, entry)
            if not item["name"] or not item["app"]:
                continue
            if item["app"] not in apps:
                apps[item["app"]] = _system_app() if item["app"] == SYSTEM_APP else _missing_app(item["app"])
            objects.append(item)
    objects.sort(key=lambda o: (o["app"].lower(), list(TYPES).index(o["type"]), o["name"].lower()))
    return {
        "types": [{"id": t["id"], "label": t["label"], "common": t["common"]} for t in TYPES.values()],
        # Alphabetical by the label people see in each box's title; the
        # directory name only breaks ties.
        "apps": sorted(apps.values(), key=lambda a: (a["label"].lower(), a["name"].lower())),
        "objects": objects,
        "warnings": ["%s could not be listed: %s" % (TYPES[t]["label"], failures[t])
                     for t in TYPES if t in failures],
        "roles": sorted(set(roles), key=lambda r: r.lower()),
        "users": sorted(set(users), key=lambda u: u.lower()),
        # splunkd lists only the caller without edit_user, and only the users the caller may grant with
        # edit_user alone (observed on 10.x). The page may say that an owner "no longer exists" only
        # when this is true, or every other person's objects would read as orphaned.
        "users_complete": bool(users_complete),
        "user": context.get("username") or "",
        "can_create_apps": can_create_apps(context),
        # The export reads the app's files, which bypasses splunkd's per-object
        # permissions: the same gate as the endpoint applies (export_core).
        "can_export": "admin_all_objects" in (context.get("capabilities") or []),
    }


def can_create_apps(context):
    caps = context.get("capabilities") or []
    return any(cap in caps for cap in CREATE_APP_CAPS)


# How many splunkd list calls run at once. Measured on 10.6.1 with 5,035
# objects: the lists took 1.02 s one after another, 0.70 s with 4 threads and
# 0.78 s with 8, because splunkd builds each big list on one thread and the
# threads then contend. The longest list (saved searches, about 0.3 ms each)
# sets a floor that more threads do not lower.
MAX_PARALLEL_LISTS = 4

# Listed first so the longest call starts at once instead of queueing last.
SLOW_TYPES = ("savedsearch", "view")


def _list_names(gateway_call, error_message):
    """Run a roles or users list: a failure is logged and gives no names."""
    return _list_names_checked(gateway_call, error_message)[0]


def _list_names_checked(gateway_call, error_message):
    """(names, listed): ``listed`` is False when the call failed, so an empty list can be told from an error."""
    try:
        return gateway_call(), True
    except GatewayError as error:
        logger.info(error_message, error)
        return [], False


def read_model(gateway):
    started = time.monotonic()
    objects_by_type = {}
    failures = {}
    order = sorted(TYPES, key=lambda type_id: type_id not in SLOW_TYPES)  # stable: slow first

    def list_type(type_id):
        try:
            return type_id, gateway.list_objects(TYPES[type_id]["endpoint"]), None
        except GatewayError as error:
            return type_id, None, str(error)

    # Each worker makes its own splunkd request and shares nothing but the
    # gateway's session key. Results are keyed by type id and build_model sorts,
    # so the order of completion does not matter.
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_LISTS) as pool:
        lists = [pool.submit(list_type, type_id) for type_id in order]
        roles_future = pool.submit(_list_names, gateway.list_role_names,
                                   "Could not list roles for the permissions editor: %s")
        users_future = pool.submit(_list_names_checked, gateway.list_user_names,
                                   "Could not list users for the owner field: %s")
        context_future = pool.submit(gateway.current_context)
        apps_future = pool.submit(gateway.list_apps)
        for future in lists:
            type_id, listed, failure = future.result()
            if failure is None:
                objects_by_type[type_id] = listed
            else:
                failures[type_id] = failure
        roles = roles_future.result()
        users, users_listed = users_future.result()
        # A failure here is not caught: the page cannot be built without them.
        context = context_future.result()
        apps_listed = apps_future.result()
    caps = context.get("capabilities") or []
    users_complete = users_listed and "edit_user" in caps and "admin_all_objects" in caps
    model = build_model(apps_listed, objects_by_type, failures, roles, users, context, users_complete)
    # Reading the files bypasses splunkd's per-object permissions, so only
    # callers who may see every object get the name of a local file (the same
    # gate as the details panel's own settings, see add_explicit).
    if "admin_all_objects" in (context.get("capabilities") or []):
        mark_local_changes(model["objects"], gateway.read_local_conf)
    # Proves which code answered (a persistent handler can keep serving old code)
    # and lets the probes tell the server's share of the page load.
    model["server_ms"] = int((time.monotonic() - started) * 1000)
    logger.info("App model for %s: %d objects, %d types listed, %d ms", context.get("username"),
                len(model["objects"]), len(objects_by_type), model["server_ms"])
    return model


def local_stanzas(text):
    """The names of the stanzas that set at least one key in this .conf text.

    A header with nothing under it does not count: there is nothing in it to remove.
    """
    return {name for name, settings in conf_core.parse_conf(text) if settings}


def local_file_path(conf, app):
    """The path of the local file as the page shows it, from the Splunk home folder."""
    if app == SYSTEM_APP:
        return "etc/system/local/%s.conf" % conf
    return "etc/apps/%s/local/%s.conf" % (app, conf)


def mark_local_changes(objects, read_local):
    """Set ``local_file`` on each shipped object whose stanza is also set in local.

    Splunk refuses to delete an object that ships in a default folder, and no
    REST call removes only its local layer (probed on 10.6.1 with a saved
    search: the typed endpoint and ``configs`` answer "cannot be deleted", the
    ``properties`` stanza DELETE answers success and changes nothing; see the
    README). So the page offers no delete and names the file whose stanza has
    to be edited instead. Only objects that are stanzas of a conf file
    qualify: a props-based object is one line of a shared stanza, and views,
    navigation, panels and lookup files are not stanzas.

    ``read_local(conf, app)`` returns the text of that app's local file or
    None; it is called once per file, however many objects the file holds.
    """
    wanted = {}
    for obj in objects:
        if obj["movable"] or obj["removable"] or obj["type"] not in STANZA_CONFS:
            continue
        wanted.setdefault((STANZA_CONFS[obj["type"]], obj["app"]), []).append(obj)
    for (conf, app), group in wanted.items():
        text = read_local(conf, app)
        names = local_stanzas(text) if text else set()
        for obj in group:
            if obj["name"] in names:
                obj["local_file"] = local_file_path(conf, app)


# ----------------------------------------------------------------- details

def build_details(type_id, entry):
    """Every setting of one object, for the side panel, values capped in size."""
    item = build_object(type_id, entry)
    settings = []
    for name in sorted((entry.get("content") or {}).keys()):
        if name.startswith("eai:acl") or name == "eai:appName" or name == "eai:userName":
            continue
        value = entry["content"][name]
        if isinstance(value, (dict, list)):
            text = json.dumps(value, sort_keys=True)
        else:
            text = as_text(value)
        truncated = len(text) > MAX_DETAIL_VALUE
        settings.append({"name": name, "value": text[:MAX_DETAIL_VALUE], "truncated": truncated})
    item["settings"] = settings
    return item


# The .conf file whose [<object name>] stanza holds each type's own settings.
# Dashboards, navigation and panels are XML files (all their settings are
# their own), props-based objects are a single line of a shared stanza (see
# PROPS_TYPES), and lookup files are files, so they are not here.
STANZA_CONFS = {
    "savedsearch": "savedsearches", "macro": "macros", "eventtype": "eventtypes", "tag": "tags",
    "transform": "transforms", "lookupdef": "transforms", "workflow": "workflow_actions",
    "timerange": "times", "datamodel": "datamodels", "collection": "collections",
    "alertaction": "alert_actions",
}

# Objects that are one line of a props.conf stanza (``EXTRACT-x``,
# ``FIELDALIAS-y``...): the entry names the stanza (``content.stanza``) and the
# line (``content.attribute``), and the stanza is shared with other objects, so
# only that one line may be written.
PROPS_TYPES = ("extraction", "fieldalias", "calcfield", "autolookup", "sourcetyperename")
PROPS_CONF = "props"

# Why a type is not editable here, for the page: view, nav and panel are one
# XML document each (the owner's decision: Splunk's own editors suit them
# better), and a lookup table file is a CSV file with no settings.
# Every other listed type is editable.
NOT_EDITABLE = ("view", "nav", "panel", "lookupfile")

# Types for which splunkd's ``fields`` are not the conf keys of the stanza
# (observed on 10.6.1: tags reports ``tags`` and ``tag\..*``, alert actions
# only ``eai:data``), so a new setting is free text there.
FREE_TEXT_TYPES = ("tag", "alertaction")

# Where an object's own stanza can be, lowest priority first: the app's
# default folder, its local folder, then the owner's private folder.
OWN_LAYERS = ("default", "local", "user")

# Bounds on a staged settings edit.
MAX_SETTINGS_PER_OBJECT = 200
MAX_SETTING_NAME = 256
MAX_SETTING_VALUE = 65536
# Control characters refused in a value: a newline and a tab are ordinary in
# searches and macros, anything else (NUL, CR, escape...) is not.
VALUE_CONTROL_RE = re.compile(u"[\u0000-\u0008\u000b-\u001f\u007f]")


def own_setting_target(type_id, entry, name):
    """Where an object's own settings live: (conf, stanza, only_attribute) or None.

    Stanza types use the object's name as stanza. A props-based object is one
    line of a stanza shared with other objects, so both the stanza and the
    line come from splunkd's own entry for it, never from the request, and
    ``only_attribute`` is that line.
    """
    if type_id in STANZA_CONFS:
        return STANZA_CONFS[type_id], name, None
    if type_id in PROPS_TYPES:
        content = entry.get("content") or {}
        stanza = as_text(content.get("stanza"))
        attribute = as_text(content.get("attribute"))
        if stanza and attribute:
            return PROPS_CONF, stanza, attribute
    return None


def _own_history(files, stanza, only=None):
    """{setting: [(layer, raw value), ...]}, lowest layer first, for one stanza."""
    history = {}
    for layer in OWN_LAYERS:
        text = files.get(layer)
        if text is None:
            continue
        for stanza_name, attrs in conf_core.parse_conf(text):
            if stanza_name != stanza:
                continue
            for attr, value in attrs.items():
                if only is not None and attr != only:
                    continue
                history.setdefault(attr, []).append((layer, value))
    return history


def _shown(attr, value):
    """(text, truncated) of a value as the panel may see it: masked, capped."""
    text = conf_core.MASK if conf_core.is_secret(attr) and value else value
    return text[:MAX_DETAIL_VALUE], len(text) > MAX_DETAIL_VALUE


def explicit_settings(files, stanza, only=None):
    """The settings set in an object's own stanza, as {name, value, layer, ...}.

    ``files`` maps a layer (default, local, user) to that file's text. Like
    btool, a later layer overrides an earlier one; ``layer`` says where the
    value in effect comes from, and ``overrides`` lists the values it hides
    (lowest layer first) so the page can show the default on request.
    [default] stanzas and other apps' files are not read: what they provide
    is what the object inherits. Secret values are masked as on the
    precedence tab, in ``overrides`` too. ``only`` limits the answer to one
    setting (a props-based object is one line of a shared stanza).
    """
    history = _own_history(files, stanza, only)
    settings = []
    for attr in sorted(history, key=str.lower):
        layer, raw = history[attr][-1]
        value, truncated = _shown(attr, raw)
        overrides = []
        for lower_layer, lower_raw in history[attr][:-1]:
            lower_value, lower_truncated = _shown(attr, lower_raw)
            overrides.append({"layer": lower_layer, "value": lower_value, "truncated": lower_truncated})
        settings.append({"name": attr, "layer": layer, "value": value, "truncated": truncated,
                         "secret": conf_core.is_secret(attr), "overrides": overrides})
    return settings


def _wildcards(fields):
    patterns = []
    for pattern in fields.get("wildcard") or []:
        try:
            patterns.append(re.compile("^(?:%s)$" % pattern))
        except re.error:
            continue
    return patterns


def add_explicit(details, gateway, type_id, ns, app, name, entry=None):
    """Add the object's own settings to ``details``, or say why they are absent.

    Reading files bypasses splunkd's per-object permissions, so, as on the
    precedence tab, only callers with admin_all_objects get them. The same
    holds for editing, whose result is verified by reading the files.
    ``editable`` says whether this caller may stage settings edits, and
    ``edit_note`` why not.
    """
    entry = entry or {}
    details.update({"explicit": None, "editable": False, "edit_layer": None, "edit_note": None,
                    "addable": [], "addable_patterns": [], "free_text": False})
    target = own_setting_target(type_id, entry, name)
    if target is None:
        details["explicit_note"] = "kind"
        details["edit_note"] = "kind"
        return details
    conf, stanza, only = target
    if "admin_all_objects" not in gateway.caller_capabilities():
        details["explicit_note"] = "capability"
        details["edit_note"] = "capability"
        return details
    files = gateway.read_own_conf(conf, app, ns if ns != "nobody" else None)
    details["explicit"] = explicit_settings(files, stanza, only)
    details["explicit_note"] = None
    details["explicit_conf"] = conf
    acl = entry.get("acl") or {}
    if not _is_true(acl.get("can_write", False)):
        details["edit_note"] = "write"
        return details
    details["editable"] = True
    details["edit_layer"] = "user" if as_text(acl.get("sharing")) == "user" else "local"
    if only is not None:
        return details    # a props-based object is its one line: nothing to add
    if type_id in FREE_TEXT_TYPES:
        details["free_text"] = True
        return details
    fields = entry.get("fields") or {}
    own = set(s["name"] for s in details["explicit"])
    names = set(fields.get("required") or []) | set(fields.get("optional") or [])
    details["addable"] = sorted((n for n in names if not n.startswith("eai:") and n not in own
                                 and not conf_core.is_secret(n)), key=str.lower)
    details["addable_patterns"] = [p for p in (fields.get("wildcard") or []) if isinstance(p, str)]
    return details


def parse_object_ref(fields, where="Request"):
    """Validate the four parts that address an object; return them as a tuple."""
    if not isinstance(fields, dict):
        raise EasyAdminError("%s must be an object." % where)
    type_id = fields.get("type")
    if type_id not in TYPES:
        raise EasyAdminError("%s has an unknown object type: %r." % (where, type_id))
    parts = [type_id]
    for part in ("ns", "app", "name"):
        parts.append(_clean_name(fields.get(part), "%s %s" % (where, part)))
    return tuple(parts)


def _clean_name(value, what):
    if not isinstance(value, str) or not value.strip():
        raise EasyAdminError("%s must be a non-empty string." % what)
    if len(value) > MAX_NAME_LENGTH:
        raise EasyAdminError("%s is longer than %d characters." % (what, MAX_NAME_LENGTH))
    if CONTROL_RE.search(value):
        raise EasyAdminError("%s contains control characters." % what)
    # Refused before anything is written: it would fail part way through an Apply.
    refuse_unencodable(value, what)
    # quote(safe="") encodes "/", but leaves a bare "." or ".." as is, which
    # would make it a relative path segment in the splunkd URL.
    if value.strip() in (".", ".."):
        raise EasyAdminError("%s is not a valid name." % what)
    return value


def _clean_roles(value, what):
    if not isinstance(value, list):
        raise EasyAdminError("%s must be a list of role names." % what)
    if len(value) > MAX_ROLES:
        raise EasyAdminError("%s lists more than %d roles." % (what, MAX_ROLES))
    roles = []
    for role in value:
        role = _clean_name(role, what).strip()
        # splunkd takes the list comma-separated, so a comma would split it.
        if "," in role:
            raise EasyAdminError("%s: a role name cannot contain a comma (%r)." % (what, role))
        if role not in roles:
            roles.append(role)
    return roles


# ----------------------------------------------------------------- changes

def parse_app_acls(raw):
    """Validate the apps whose own permissions change: [{app, sharing, read, write}].

    The owner is never taken from the request: splunkd needs one on the acl
    POST, so the app's current owner is read at Apply (as Splunk Web's own
    page, which has no owner field, does).
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise EasyAdminError("'app_acls' must be a list.")
    if len(raw) > MAX_APP_ACLS:
        raise EasyAdminError("At most %d apps can have their permissions changed at once." % MAX_APP_ACLS)
    specs = []
    seen = set()
    for position, entry in enumerate(raw, 1):
        where = "App permissions %d" % position
        if not isinstance(entry, dict):
            raise EasyAdminError("%s must be an object." % where)
        unknown = sorted(str(key) for key in entry if key not in APP_ACL_KEYS)
        if unknown:
            raise EasyAdminError("%s has settings that are not accepted: %s." % (where, ", ".join(unknown)))
        name = _clean_name(entry.get("app"), "%s: the app" % where)
        if not APP_NAME_RE.match(name) or name == SYSTEM_APP:
            raise EasyAdminError('%s: "%s" is not a valid app to change.' % (where, name[:100]))
        if name in seen:
            raise EasyAdminError('%s: the app "%s" is named twice in this request.' % (where, name))
        seen.add(name)
        sharing = entry.get("sharing")
        if sharing not in APP_SHARING:
            raise EasyAdminError("%s: sharing must be one of: %s." % (where, ", ".join(APP_SHARING)))
        specs.append({"app": name, "sharing": sharing,
                      "read": _clean_roles(entry.get("read"), "%s: the read roles" % where),
                      "write": _clean_roles(entry.get("write"), "%s: the write roles" % where)})
    return specs


def app_acl_postargs(spec, owner):
    """The form fields for apps/local/<app>/acl. An empty role list is sent as ""."""
    return {"sharing": spec["sharing"], "owner": owner,
            "perms.read": ",".join(spec["read"]), "perms.write": ",".join(spec["write"])}


def _apply_app_acl(gateway, spec, user):
    """Change one app's permissions; returns its per-app result."""
    name = spec["app"]

    def failed(message):
        return {"app": name, "status": "error", "message": message}

    try:
        current = build_app(gateway.get_app(name))
        if not current["can_change_perms"]:
            logger.warning("user=%s action=app_acl app=%s refused: splunkd does not allow this account to change it",
                           user, json.dumps(name))
            return failed('You are not allowed to change the permissions of the app "%s".' % name)
        if not current["can_share_" + spec["sharing"]]:
            logger.warning("user=%s action=app_acl app=%s refused: cannot share as %s", user, json.dumps(name),
                           spec["sharing"])
            return failed('You are not allowed to share the app "%s" with %s.' % (
                name, "all apps" if spec["sharing"] == "global" else "this app only"))
        gateway.set_app_acl(name, app_acl_postargs(spec, current["owner"]))
    except GatewayError as error:
        logger.warning("user=%s action=app_acl app=%s refused: status=%s %s",
                       user, json.dumps(name), error.status, json.dumps(str(error)))
        if error.status == 404:
            return failed('The app "%s" is no longer installed. Reload the page.' % name)
        return failed('The permissions of the app "%s" were not changed: %s' % (name, error))
    logger.info("user=%s action=app_acl app=%s acl=%s", user, json.dumps(name),
                json.dumps({"sharing": spec["sharing"], "read": spec["read"], "write": spec["write"]},
                           sort_keys=True))
    return {"app": name, "status": "applied", "message": 'Changed the permissions of the app "%s".' % name}


def _app_text(value, what, maximum, required=False):
    if value is None or value == "":
        if required:
            raise EasyAdminError("%s is required." % what)
        return ""
    if not isinstance(value, str):
        raise EasyAdminError("%s must be text." % what)
    value = value.strip()
    if required and not value:
        raise EasyAdminError("%s is required." % what)
    if len(value) > maximum:
        raise EasyAdminError("%s is longer than %d characters." % (what, maximum))
    if CONTROL_RE.search(value):
        raise EasyAdminError("%s contains control characters." % what)
    refuse_unencodable(value, what)
    return value


def parse_new_apps(raw, existing_names=()):
    """Validate the apps to create. Returns a list of clean specs.

    ``existing_names`` are the apps already on the target. Names are compared
    case-insensitively, as app directories are on Windows and macOS file
    systems, so "Search" is refused beside "search".
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise EasyAdminError("'apps' must be a list.")
    if len(raw) > MAX_NEW_APPS:
        raise EasyAdminError("At most %d apps can be created at once." % MAX_NEW_APPS)
    taken = set(name.lower() for name in existing_names)
    taken.add(SYSTEM_APP)
    specs = []
    for position, entry in enumerate(raw, 1):
        where = "App %d" % position
        if not isinstance(entry, dict):
            raise EasyAdminError("%s must be an object." % where)
        unknown = sorted(str(key) for key in entry if key not in NEW_APP_KEYS)
        if unknown:
            raise EasyAdminError("%s has settings that are not accepted: %s." % (where, ", ".join(unknown)))
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise EasyAdminError("%s needs an app ID." % where)
        name = name.strip()
        if len(name) > MAX_APP_NAME:
            raise EasyAdminError("%s: the app ID is longer than %d characters." % (where, MAX_APP_NAME))
        if not APP_NAME_RE.match(name) or name in (".", ".."):
            raise EasyAdminError('%s: "%s" is not a valid app ID. Use letters, digits, "_", "-" and ".", '
                                 "starting with a letter, digit or \"_\"." % (where, name))
        if name.lower() in taken:
            raise EasyAdminError('%s: an app called "%s" already exists, or is named twice in this request.'
                                 % (where, name))
        taken.add(name.lower())
        label = _app_text(entry.get("label"), "%s: the label" % where, LABEL_MAX, required=True)
        if len(label) < LABEL_MIN:
            raise EasyAdminError("%s: the label must be at least %d characters." % (where, LABEL_MIN))
        if label.lower().startswith("splunk for"):
            raise EasyAdminError('%s: the label cannot start with "Splunk for".' % where)
        visible = entry.get("visible", True)
        if not isinstance(visible, bool):
            raise EasyAdminError("%s: 'visible' must be true or false." % where)
        version = _app_text(entry.get("version"), "%s: the version" % where, MAX_VERSION) or DEFAULT_APP_VERSION
        if not VERSION_RE.match(version):
            raise EasyAdminError("%s: \"%s\" is not a valid version." % (where, version))
        specs.append({
            "name": name, "label": label, "visible": visible, "version": version,
            "description": _app_text(entry.get("description"), "%s: the description" % where, MAX_APP_TEXT),
            "author": _app_text(entry.get("author"), "%s: the author" % where, MAX_APP_TEXT),
        })
    return specs


def create_app_args(spec):
    """The exact form fields for POST apps/local; nothing else is ever sent."""
    args = {"name": spec["name"], "template": APP_TEMPLATE, "label": spec["label"],
            "visible": "1" if spec["visible"] else "0", "version": spec["version"]}
    for field in ("description", "author"):
        if spec.get(field):
            args[field] = spec[field]
    return args


def _create_one(gateway, spec, user):
    """Create one app; returns its per-app result."""
    name = spec["name"]
    try:
        gateway.create_app(create_app_args(spec))
    except GatewayError as error:
        logger.warning("user=%s action=create_app app=%s refused: status=%s %s",
                       user, json.dumps(name), error.status, json.dumps(str(error)))
        if error.status == 409:
            message = 'An app called "%s" already exists, so it was not created.' % name
        else:
            message = 'The app "%s" was not created: %s' % (name, error)
        return {"name": name, "status": "error", "message": message}
    logger.info("user=%s action=create_app app=%s label=%s version=%s",
                user, json.dumps(name), json.dumps(spec["label"]), json.dumps(spec["version"]))
    return {"name": name, "status": "applied", "message": 'Created the app "%s".' % name}


RESERVED_FORM_KEYS = frozenset(("output_mode", "name", "owner", "sharing", "app", "count", "f"))


def parse_settings(raw, type_id, where):
    """Validate the settings edits of one change: [{name, value, previous}].

    ``previous`` is the value the page saw (null for a setting the object did
    not have), checked again at Apply so an edit never overwrites a change
    made elsewhere. Names are checked against what the object may hold when
    it is applied (that needs splunkd's own entry for it); here only their
    shape. Secrets are masked on the page, so they are not edited here.
    """
    if type_id in NOT_EDITABLE:
        raise EasyAdminError("%s: the settings of %s objects cannot be edited here." % (
            where, TYPES[type_id]["label"].lower()))
    if not isinstance(raw, list) or not raw:
        raise EasyAdminError("%s: 'settings' must be a non-empty list." % where)
    if len(raw) > MAX_SETTINGS_PER_OBJECT:
        raise EasyAdminError("%s: at most %d settings can be changed on one object." % (
            where, MAX_SETTINGS_PER_OBJECT))
    settings = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            raise EasyAdminError("%s: each setting must be an object." % where)
        name = item.get("name")
        if not isinstance(name, str) or not name or len(name) > MAX_SETTING_NAME:
            raise EasyAdminError("%s: a setting needs a name of 1 to %d characters." % (where, MAX_SETTING_NAME))
        if (CONTROL_RE.search(name) or "=" in name or name[0] in "[#" or name != name.strip()
                or name.startswith("eai:")):
            raise EasyAdminError("%s: %r is not a name a setting can have." % (where, name))
        refuse_unencodable(name, "%s: a setting's name" % where)
        if name in RESERVED_FORM_KEYS:
            # These are splunkd's own form parameters, not settings: sent in the
            # POST body they would change the request, not the object.
            raise EasyAdminError('%s: "%s" is reserved by splunkd and cannot be a setting.' % (where, name))
        if conf_core.is_secret(name):
            raise EasyAdminError('%s: "%s" looks like a secret, and secrets are not edited here.' % (where, name))
        if name in seen:
            raise EasyAdminError("%s: the setting \"%s\" is listed twice." % (where, name))
        seen.add(name)
        value = item.get("value")
        if not isinstance(value, str):
            raise EasyAdminError('%s: the value of "%s" must be text.' % (where, name))
        if len(value) > MAX_SETTING_VALUE:
            raise EasyAdminError('%s: the value of "%s" is longer than %d characters.' % (
                where, name, MAX_SETTING_VALUE))
        if VALUE_CONTROL_RE.search(value):
            raise EasyAdminError('%s: the value of "%s" contains control characters.' % (where, name))
        refuse_unencodable(value, '%s: the value of "%s"' % (where, name))
        if "previous" not in item:
            raise EasyAdminError('%s: "%s" needs the value it had when the page loaded ("previous").' % (where, name))
        previous = item.get("previous")
        if previous is not None and (not isinstance(previous, str) or len(previous) > MAX_SETTING_VALUE):
            raise EasyAdminError('%s: "previous" of "%s" must be text or null.' % (where, name))
        refuse_unencodable(previous or "", '%s: the previous value of "%s"' % (where, name))
        settings.append({"name": name, "value": value, "previous": previous})
    return settings


def parse_changes(raw, allow_empty=False):
    """Validate the page's change list. One entry per object, all of its edits.

    Each entry addresses the object where the page last saw it (type, ns,
    app, name) and carries any of: ``move_to`` or ``copy_to`` (an app name),
    ``acl`` (sharing, owner, read, write), ``settings`` and ``delete`` (true,
    alone). ``disabled`` (true to disable, false to enable) goes with a move,
    ``acl`` or ``settings``, never with ``delete`` or ``copy_to``.
    ``clone_as`` (a new name, alone) makes a second object in the same app;
    its entry is keyed by the *new* object, so one source can have several.
    ``allow_empty`` is for a request that creates apps and changes nothing.
    """
    if raw is None and allow_empty:
        return []
    if not isinstance(raw, list):
        raise EasyAdminError("'changes' must be a list.")
    if not raw and not allow_empty:
        raise EasyAdminError("There are no changes to apply.")
    if len(raw) > MAX_CHANGES:
        raise EasyAdminError("At most %d objects can be changed at once." % MAX_CHANGES)
    changes = []
    seen = set()
    for position, entry in enumerate(raw, 1):
        where = "Change %d" % position
        type_id, ns, app, name = parse_object_ref(entry, where)
        clone_as = entry.get("clone_as")
        if clone_as is not None:
            clone_as = _clean_name(clone_as, "%s clone_as" % where)
            if clone_as != clone_as.strip():
                raise EasyAdminError("%s: clone_as has leading or trailing spaces." % where)
            if clone_as == name:
                raise EasyAdminError('%s: the clone of "%s" must differ in name from it.' % (where, name))
            if not TYPES[type_id]["clone"]:
                raise EasyAdminError("%s: %s objects cannot be cloned." % (where, TYPES[type_id]["label"]))
            if any(entry.get(k) is not None for k in ("move_to", "copy_to", "acl", "settings", "delete", "disabled")):
                raise EasyAdminError("%s: a clone is staged on its own." % where)
        key = object_key(type_id, ns, app, clone_as if clone_as is not None else name)
        if key in seen:
            raise EasyAdminError("%s repeats an object listed earlier: \"%s\"." % (where, name))
        seen.add(key)
        change = {"key": key, "type": type_id, "ns": ns, "app": app, "name": name,
                  "move_to": None, "copy_to": None, "acl": None, "delete": False, "settings": None,
                  "disabled": None, "clone_as": clone_as}
        if clone_as is not None:
            changes.append(change)
            continue

        if entry.get("delete") is not None:
            if entry.get("delete") is not True:
                raise EasyAdminError("%s: 'delete' must be true when present." % where)
            if entry.get("disabled") is not None:
                raise EasyAdminError("%s: a deleted object cannot also be disabled or enabled." % where)
            if any(entry.get(k) is not None for k in ("move_to", "copy_to", "acl", "settings")):
                raise EasyAdminError("%s: a deleted object cannot also be moved, copied or changed." % where)
            change["delete"] = True

        if entry.get("disabled") is not None:
            # Exactly a JSON boolean: 1, "1" and "true" are refused so that a
            # sloppy client cannot disable an object by accident.
            if not isinstance(entry.get("disabled"), bool):
                raise EasyAdminError("%s: 'disabled' must be true or false." % where)
            if entry.get("copy_to") is not None:
                raise EasyAdminError("%s: a copy cannot be disabled or enabled in the same Apply. "
                                     "Apply the copy first, then disable the object you mean." % where)
            if not TYPES[type_id]["toggle"]:
                raise EasyAdminError("%s: %s objects cannot be disabled or enabled." % (
                    where, TYPES[type_id]["label"]))
            change["disabled"] = entry.get("disabled")

        if entry.get("settings") is not None:
            change["settings"] = parse_settings(entry.get("settings"), type_id, where)

        if entry.get("move_to") is not None and entry.get("copy_to") is not None:
            raise EasyAdminError("%s: an object is either moved or copied, not both." % where)
        for field, verb in (("move_to", "moved"), ("copy_to", "copied")):
            if entry.get(field) is None:
                continue
            target = _clean_name(entry.get(field), "%s %s" % (where, field))
            if not APP_NAME_RE.match(target) or target == SYSTEM_APP:
                raise EasyAdminError("%s: %r is not an app that objects can be %s to." % (where, target, verb))
            if target == app:
                raise EasyAdminError("%s: \"%s\" is already in \"%s\"." % (where, name, app))
            if field == "copy_to" and TYPES[type_id]["copy"] is None:
                raise EasyAdminError("%s: %s objects cannot be copied." % (where, TYPES[type_id]["label"]))
            change[field] = target

        if entry.get("acl") is not None:
            acl = entry.get("acl")
            if not isinstance(acl, dict):
                raise EasyAdminError("%s: 'acl' must be an object." % where)
            sharing = acl.get("sharing")
            if sharing not in SHARING:
                raise EasyAdminError("%s: sharing must be one of %s." % (where, ", ".join(SHARING)))
            clean = {"sharing": sharing,
                     "owner": _clean_name(acl.get("owner"), "%s owner" % where).strip()}
            if sharing != "user":
                # A private object has no role permissions: only its owner sees it.
                clean["read"] = _clean_roles(acl.get("read", []), "%s read" % where)
                clean["write"] = _clean_roles(acl.get("write", []), "%s write" % where)
            change["acl"] = clean

        if not (change["delete"] or change["move_to"] or change["copy_to"] or change["acl"] or change["settings"]
                or change["disabled"] is not None):
            raise EasyAdminError("%s for \"%s\" changes nothing." % (where, name))
        changes.append(change)
    return changes


def acl_postargs(acl):
    """The form fields for <object>/acl.

    splunkd requires ``sharing`` on every acl POST, even to change only the
    owner (observed: HTTP 400 "required arguments are missing: sharing").
    Role lists go comma-separated; an empty list is sent as "".
    """
    args = {"sharing": acl["sharing"], "owner": acl["owner"]}
    if acl["sharing"] != "user":
        args["perms.read"] = ",".join(acl["read"])
        args["perms.write"] = ",".join(acl["write"])
    return args


def get_in_app(gateway, type_id, ns, app, name, full=False):
    """The object called ``name`` that lives in ``app``, or GatewayError 404.

    A GET under /servicesNS/<ns>/<app>/ returns any object *visible* from
    that app, and an object shared with all apps is visible from every app
    (observed on 10.6.1: the search app's global objects answered under
    launcher). Acting on what came back could change another app's object,
    so the answer counts only when its own acl.app is ``app``.
    """
    entry = gateway.get_object(object_path(type_id, ns, app, name), full=full)
    if as_text((entry.get("acl") or {}).get("app")) != app:
        raise GatewayError('"%s" is not in "%s".' % (name, app), status=404)
    return entry


def copy_args(entry):
    """The form fields that recreate ``entry`` through its endpoint's create.

    splunkd lists, per object, the fields its endpoint accepts: ``required``,
    ``optional`` and ``wildcard`` patterns (such as ``action\\..*``). Only
    those are sent; ``eai:*`` metadata is not, except ``eai:data`` (a
    dashboard's or data model's source). Booleans and numbers go as text.
    """
    fields = entry.get("fields") or {}
    allowed = set(fields.get("required") or []) | set(fields.get("optional") or [])
    wildcards = _wildcards(fields)
    args = {}
    for attr, value in (entry.get("content") or {}).items():
        if value is None or (attr.startswith("eai:") and attr != "eai:data"):
            continue
        if attr not in allowed and not any(w.match(attr) for w in wildcards):
            continue
        if isinstance(value, bool):
            value = "1" if value else "0"
        elif isinstance(value, (int, float)):
            value = str(value)
        elif isinstance(value, dict):
            continue
        args[attr] = value
    args["name"] = as_text(entry.get("name"))
    return args


_PROPS_PREFIX = {"extraction": ("EXTRACT-", "REPORT-"), "fieldalias": ("FIELDALIAS-",),
                 "calcfield": ("EVAL-",), "autolookup": ("LOOKUP-",)}
_ALIAS_RE = re.compile(r"^alias\.\d+\.(.+)$")
_OUTPUT_RE = re.compile(r"^lookup\.field\.output\.\d+\.(.+)$")


def _index_of(key):
    match = re.search(r"\.(\d+)\.", key)
    return int(match.group(1)) if match else 0


def _text(value):
    if isinstance(value, bool):
        return "1" if value else "0"
    return as_text(value)


def props_copy_args(type_id, entry):
    """The create arguments of a props-based object, from what splunkd reports for it.

    The create endpoints name their fields differently from the listing
    (observed on 10.6.1): an extraction lists ``type: Inline`` and the create
    wants EXTRACT or REPORT; aliases and automatic lookups list their fields
    with an index (``alias.0.a``, ``lookup.field.output.0.f``) that the create
    refuses. Everything is read from ``content`` and the entry's name is not
    parsed, as a stanza may contain ``::`` and spaces. A missing part raises
    EasyAdminError naming it: nothing is posted from a guess.
    """
    content = entry.get("content") or {}

    def need(key):
        value = content.get(key)
        if value is None or as_text(value) == "":
            raise EasyAdminError("splunkd did not report its %s." % key)
        return as_text(value)

    if type_id == "sourcetyperename":
        return {"name": need("stanza"), "value": need("value")}
    attribute = need("attribute")
    prefix = next((p for p in _PROPS_PREFIX[type_id] if attribute.startswith(p)), None)
    if prefix is None or len(attribute) == len(prefix):
        raise EasyAdminError("splunkd did not report its name in the form %s<name>." % _PROPS_PREFIX[type_id][0])
    args = {"name": attribute[len(prefix):], "stanza": need("stanza")}
    if type_id == "extraction":
        args["type"] = "EXTRACT" if prefix == "EXTRACT-" else "REPORT"
        args["value"] = need("value")
        if content.get("safe_encoding") not in (None, ""):
            args["safe_encoding"] = _text(content["safe_encoding"])
    elif type_id == "fieldalias":
        args["overwrite"] = _text(content.get("overwrite", False))
        aliases = sorted((k for k in content if _ALIAS_RE.match(k)), key=_index_of)
        for key in aliases:
            args["alias." + _ALIAS_RE.match(key).group(1)] = _text(content[key])
        if not aliases:
            raise EasyAdminError("splunkd did not report its aliases.")
    elif type_id == "calcfield":
        args["name"] = as_text(content.get("field.name")) or args["name"]
        args["value"] = need("value")
    else:  # autolookup
        args["transform"] = need("transform")
        args["overwrite"] = _text(content.get("overwrite", False))
        for key in sorted((k for k in content if k.startswith("lookup.field.")), key=_index_of):
            match = _OUTPUT_RE.match(key)
            args[("lookup.field.output." + match.group(1)) if match else key] = _text(content[key])
    return args


def tag_copy_args(entry):
    """The create arguments of a tag: its name (field=value) and one ``tag.<n>`` per enabled tag.

    splunkd reports only enabled tags, so a disabled one is not copied.
    """
    names = [t for t in as_list((entry.get("content") or {}).get("tags")) if t]
    if not names:
        raise EasyAdminError("splunkd did not report any enabled tag on it.")
    args = {"name": as_text(entry.get("name"))}
    for index, tag in enumerate(names):
        args["tag.%d" % index] = tag
    return args


def lookup_source_ok(path, splunk_home):
    """True when ``path`` is a file inside an app's (or a user's) lookups folder.

    The path is what splunkd reported for a lookup table file; it is checked
    before the file is staged because the handler runs as the Splunk user,
    which can read far more than the caller may. ``path`` must be absolute,
    free of ``..`` and exactly ``<home>/etc/apps/<app>/lookups/<file>`` or
    ``<home>/etc/users/<user>/<app>/lookups/<file>``. The caller resolves links
    first (os.path.realpath) and refuses anything that is not a regular file.
    """
    if not path or "\x00" in path or ".." in path.replace("\\", "/").split("/"):
        return False
    home = splunk_home.replace("\\", "/").rstrip("/")
    parts = path.replace("\\", "/")
    if not parts.startswith(home + "/etc/"):
        return False
    rest = parts[len(home) + len("/etc/"):].split("/")
    if rest[0] == "apps":
        return len(rest) == 4 and rest[2] == "lookups" and all(rest[1:])
    if rest[0] == "users":
        return len(rest) == 5 and rest[3] == "lookups" and all(rest[1:])
    return False


def _make_copy(gateway, change, entry, user, target, new_name, action, past, noun):
    """Create ``entry``'s object as ``new_name`` in ``target``; returns (status, message).

    The shared body of a copy to another app and a clone in the same one.
    ``action`` is the log verb, ``past`` the verb in messages ("copied",
    "cloned") and ``noun`` what the new object is called in the refusal.
    """
    type_id, ns, name = change["type"], change["ns"], change["name"]
    new_path = object_path(type_id, ns, target, new_name)
    try:
        get_in_app(gateway, type_id, ns, target, new_name)
        return "error", '"%s" already exists in "%s", so %s was not %s.' % (
            new_name, target, '"%s"' % name if new_name != name else "it", past)
    except GatewayError as error:
        if error.status != 404:
            raise
    full = get_in_app(gateway, type_id, ns, change["app"], name, full=True)
    mode = TYPES[type_id]["copy"]
    label = TYPES[type_id]["label"]
    collection = "/servicesNS/%s/%s/%s" % (path_part(ns), path_part(target), TYPES[type_id]["endpoint"])
    if mode == "tags":
        # Unlike every other check, this one deliberately does not use
        # get_in_app: a tag for this field=value visible from the target at all
        # (shared with all apps from elsewhere) is the very reason splunkd
        # would answer 200 and write nothing.
        try:
            visible = gateway.get_object(new_path)
        except GatewayError as error:
            if error.status != 404:
                raise
        else:
            home = as_text((visible.get("acl") or {}).get("app")) or "another app"
            if as_text((visible.get("acl") or {}).get("sharing")) == "global":
                return "error", ('%s "%s" was not copied to "%s": a tag for it is shared with all apps from "%s", '
                                 'so splunkd would not write a copy in "%s". Share it with its app only, or '
                                 'move it.' % (label, name, target, home, target))
            return "error", ('%s "%s" was not copied to "%s": a tag for the same field and value is already '
                             'visible there (from "%s"), so splunkd would not write a copy.' % (
                                 label, name, target, home))
    try:
        if mode == "lookupfile":
            # The path comes from splunkd's own entry for the object, read with
            # the caller's token: never from the request.
            gateway.copy_lookup_file(as_text((full.get("content") or {}).get("eai:data")), ns, target, new_name)
        else:
            if mode == "props":
                args = props_copy_args(type_id, full)
            elif mode == "tags":
                args = tag_copy_args(full)
            else:
                args = copy_args(full)
                args["name"] = new_name
            gateway.create_object(collection, args)
    except EasyAdminError as error:
        return "error", '%s "%s" could not be %s: %s' % (label, name, past, error)
    # The new object gets the source's sharing, owner and roles. A private one
    # already has its owner's namespace, and splunkd keeps it private.
    acl = entry.get("acl") or {}
    sharing = as_text(acl.get("sharing")) or "app"
    if sharing in ("app", "global"):
        perms = acl.get("perms") or {}
        try:
            gateway.set_acl(new_path, acl_postargs({
                "sharing": sharing, "owner": as_text(acl.get("owner")) or "nobody",
                "read": as_list(perms.get("read")), "write": as_list(perms.get("write"))}))
        except GatewayError as error:
            # A copy left with the owner and sharing splunkd gave it on create
            # could run (a scheduled report) or be visible as someone else, so
            # it is removed again rather than kept half-made.
            try:
                gateway.delete_object(new_path)
                undone = "the %s was removed again" % noun
            except GatewayError as cleanup:
                logger.warning("user=%s %s of %s as %s in %s left behind: %s",
                               user, noun, json.dumps(name), json.dumps(new_name), target, cleanup)
                undone = 'the %s could not be removed and is still in "%s": check its permissions' % (noun, target)
            logger.warning("user=%s %s of %s as %s in %s: permissions refused: %s",
                           user, noun, json.dumps(name), json.dumps(new_name), target, error)
            if new_name == name:
                return "error", '"%s" was not %s to "%s": its permissions could not be set (%s), so %s.' % (
                    name, past, target, error, undone)
            return "error", '"%s" was not %s as "%s" in "%s": its permissions could not be set (%s), so %s.' % (
                name, past, new_name, target, error, undone)
    # Logged last, so a copy that is refused and removed leaves only its warning:
    # Recent changes reads this line as an applied change.
    logger.info("user=%s action=%s type=%s app=%s to=%s owner_ns=%s name=%s as=%s",
                user, action, type_id, change["app"], target, ns, json.dumps(name), json.dumps(new_name))
    return "applied", None


def _copy_one(gateway, change, entry, user):
    """Create a copy of the object in ``copy_to``; returns (status, message)."""
    type_id, name, target = change["type"], change["name"], change["copy_to"]
    status, message = _make_copy(gateway, change, entry, user, target, name, "copy", "copied", "copy")
    if status == "error":
        return status, message
    change["copied"] = True
    return "applied", 'Copied %s "%s" to "%s".' % (TYPES[type_id]["label"].lower(), name, target)


def _clone_one(gateway, change, user):
    """Create ``clone_as`` next to the object, in the same app. (status, message, None)."""
    type_id, ns, app, name, new_name = (change["type"], change["ns"], change["app"], change["name"],
                                        change["clone_as"])
    try:
        entry = get_in_app(gateway, type_id, ns, app, name)
    except GatewayError as error:
        if error.status == 404:
            return ("error", '"%s" is no longer in "%s": it was moved, renamed or deleted elsewhere. '
                    "Reload to see where it is now." % (name, app), None)
        raise
    status, message = _make_copy(gateway, change, entry, user, app, new_name, "clone", "cloned", "clone")
    if status == "error":
        return status, message, None
    return ("applied", 'Cloned %s "%s" as "%s" in "%s".' % (
        TYPES[type_id]["label"].lower(), name, new_name, app), None)


def _squash(text):
    """Whitespace-insensitive form, to compare a value with what the file holds.

    A conf file keeps a multi-line value with continuation backslashes, and
    trims the ends, so the comparison ignores the whitespace layout only.
    """
    return " ".join((text or "").replace("\\\n", "\n").split())


def _apply_settings(gateway, change, user):
    """Write the staged settings of one object. Returns (status, message).

    The write goes to ``configs/conf-<conf>/<stanza>`` and not to the type's
    own endpoint: on 10.6.1 that wrote exactly the posted keys into the app's
    local file (or the owner's folder for a private object, or etc/system/
    local), kept the object's sharing and roles, and created the file when
    the app had none. The type endpoints refuse partial edits (a macro needs
    ``definition`` and ``args`` again, a transform its REGEX) and one dropped
    an alias that was not posted. splunkd can answer 200 and write nothing
    for props and tags, so the result is read back from the files. When the
    file cannot be read at all, the settings count as written:
    ``change["unchecked"]`` is set and the message says so.
    """
    type_id, ns, app, name = change["type"], change["ns"], change["app"], change["name"]
    label = TYPES[type_id]["label"].lower()
    settings = change["settings"]
    try:
        entry = get_in_app(gateway, type_id, ns, app, name, full=True)
    except GatewayError as error:
        if error.status == 404:
            return ("error", '"%s" is no longer in "%s": it was moved, renamed or deleted elsewhere. '
                    "Reload to see where it is now." % (name, app))
        raise
    target = own_setting_target(type_id, entry, name)
    if target is None:
        return "error", 'The settings of "%s" cannot be edited here.' % name
    if "admin_all_objects" not in gateway.caller_capabilities():
        return "error", "Editing settings needs the admin_all_objects capability, as it reads the configuration files."
    acl = entry.get("acl") or {}
    if not _is_true(acl.get("can_write", False)):
        return "error", 'Your account cannot write to "%s".' % name
    conf, stanza, only = target
    reader_user = ns if ns != "nobody" else None
    layer = "user" if as_text(acl.get("sharing")) == "user" else "local"

    history = _own_history(gateway.read_own_conf(conf, app, reader_user), stanza, only)
    # Compare with the value in effect in the object's own files, where the
    # page saw it: a change made elsewhere since is not silently overwritten.
    for item in settings:
        current = history[item["name"]][-1][1] if item["name"] in history else None
        if current != item["previous"]:
            return "error", ('The settings of "%s" changed since the page loaded ("%s" is not as it was). '
                             "Reload to see the current values and decide again." % (name, item["name"]))

    fields = entry.get("fields") or {}
    allowed = set(fields.get("required") or []) | set(fields.get("optional") or [])
    wildcards = _wildcards(fields)
    for item in settings:
        setting = item["name"]
        if only is not None:
            # An object is exactly one line of a stanza shared with others:
            # any other key would change other objects.
            ok = setting == only
        else:
            ok = (setting in history or type_id in FREE_TEXT_TYPES or setting in allowed
                  or any(w.match(setting) for w in wildcards))
        if not ok:
            return "error", ('"%s" is not a setting splunkd lists for %s "%s", so it was not written.' % (
                setting, label, name) if only is None else
                '%s "%s" is the single setting "%s"; other settings of its stanza belong to other objects.' % (
                    TYPES[type_id]["label"], name, only))

    gateway.set_conf(ns, app, conf, stanza, dict((s["name"], s["value"]) for s in settings))

    unchecked = None   # why the file could not be read back
    missing = []
    try:
        after = _own_history(gateway.read_own_conf(conf, app, reader_user, must_read=layer), stanza, only)
    except GatewayError as error:
        # Splunk accepted the write: "nothing was changed" would be untrue.
        unchecked = "%s.conf could not be read: %s" % (conf, error)
    else:
        for item in settings:
            seen = dict(after.get(item["name"], []))
            if layer not in seen or _squash(seen[layer]) != _squash(item["value"]):
                missing.append(item["name"])
    if missing:
        logger.warning("user=%s action=settings type=%s app=%s owner_ns=%s name=%s keys=%s did not reach the %s file",
                       user, type_id, app, ns, json.dumps(name), json.dumps(missing), layer)
        return "error", ('splunkd accepted the change to "%s" but %s did not reach %s\'s %s file; '
                         "nothing was changed for %s." % (name, ", ".join('"%s"' % m for m in missing), app,
                                                          "private" if layer == "user" else "local",
                                                          "them" if len(missing) > 1 else "it"))
    # Names only: a value can be a search, a path or a credential in a custom key.
    logger.info("user=%s action=settings type=%s app=%s owner_ns=%s name=%s keys=%s",
                user, type_id, app, ns, json.dumps(name), json.dumps([s["name"] for s in settings]))
    message = 'Changed %s of %s "%s".' % (plural_settings(len(settings)), label, name)
    if unchecked is not None:
        # Not the audit shape: Recent changes shows the line above as Applied, which it was.
        logger.warning("%s %s in %s had its settings saved by %s but they could not be read back: %s",
                       type_id, json.dumps(name), app, user, CONTROL_RE.sub(" ", unchecked))
        change["unchecked"] = True
        message += " Saved, but not checked (%s). Reload to see what Splunk holds." % unchecked
    return "applied", message


def plural_settings(count):
    return "%d setting%s" % (count, "" if count == 1 else "s")


def _apply_one(gateway, change, user):
    """Apply one object's edits. Returns (status, message, moved_to).

    Settings go first, so the values checked against ``previous`` are the
    ones the page saw before anything moved. Each later step reports what
    already happened if it fails.
    """
    if change.get("clone_as") is not None:
        return _clone_one(gateway, change, user)
    if not change.get("settings"):
        return _apply_object(gateway, change, user)
    status, message = _apply_settings(gateway, change, user)
    if status == "error":
        return status, message, None
    change["settings_applied"] = True
    # A later failure makes the whole result an error, which is not "applied but unchecked":
    # what is known of the settings goes into its message instead.
    unchecked = change.pop("unchecked", False)
    changed = 'The settings of "%s" were changed%s, but the rest was not: ' % (
        change["name"], " (not checked: their file could not be read)" if unchecked else "")
    if not (change["move_to"] or change["copy_to"] or change["acl"] or change["disabled"] is not None):
        change["unchecked"] = unchecked
        return status, message, None
    try:
        rest = _apply_object(gateway, change, user)
    except GatewayError as error:
        return "error", "%s%s" % (changed, error), None
    if rest[0] == "error":
        return "error", changed + rest[1], rest[2]
    change["unchecked"] = unchecked or change.get("unchecked", False)
    # "skipped" (already in the state asked for) still wrote the settings.
    return "applied", "%s %s" % (message, rest[1]), rest[2]


def final_namespace(change):
    """The namespace an object is in once the staged change is applied.

    A permission change moves a private object to ``nobody`` when it is shared
    with an app or everyone, and a shared one to its new owner when it is made
    private (observed on 10.6.1). An action sent to the old namespace answered
    200 and made a second, private, disabled copy, or answered 404.
    """
    acl = change["acl"] if change.get("acl_applied") else None
    if acl is None:
        return change["ns"]
    return acl["owner"] if acl["sharing"] == "user" else "nobody"


def _done_text(change, moved_to):
    """What a failing later step must say was already done, or None."""
    done = []
    if moved_to:
        done.append('moved to "%s"' % moved_to)
    elif change.get("copied"):
        done.append('copied to "%s"' % change["copy_to"])
    if change.get("acl_applied"):
        done.append("its permissions were changed")
    if not done:
        return None
    text = " and ".join(done)
    return text[0].upper() + text[1:]


def _toggle_step(gateway, change, user, wanted, toggling, moved_to):
    """Disable or enable the object where it now is. (status, message, moved_to).

    It goes last, to the namespace and app the object ends up in, and the
    result is read back: splunkd answers 200 to an action it did not carry
    out (a data model, or the wrong namespace). When the read back cannot be
    made at all, the change counts as applied: ``change["unchecked"]`` is set
    and the message says it was not checked. A "not found" answer is not that,
    and stays an error.
    """
    type_id, name = change["type"], change["name"]
    label = TYPES[type_id]["label"].lower()
    ns, app = final_namespace(change), moved_to or change["app"]
    word = "disabled" if wanted else "enabled"
    done = _done_text(change, moved_to)
    if not toggling:
        # Someone else already put it in this state: not an error, not a change.
        logger.debug("user=%s toggle skipped: %s %s is already %s", user, type_id, json.dumps(name), word)
        if not done and not change.get("settings_applied"):
            return ("skipped", '%s "%s" was already %s; nothing was changed.' % (
                TYPES[type_id]["label"], name, word), None)
        return ("applied", "%s. It was already %s." % (_changed_text(change, label, moved_to, None), word)
                if done else "It was already %s." % word, moved_to)
    path = object_path(type_id, ns, app, name)
    unchecked = None   # why the result could not be read back
    try:
        gateway.set_enabled(path, wanted)
        try:
            after = get_in_app(gateway, type_id, ns, app, name)
        except GatewayError as error:
            if error.status == 404:
                raise
            unchecked = error
        else:
            if _is_true((after.get("content") or {}).get("disabled", False)) != wanted:
                raise GatewayError('Splunk accepted the request, but "%s" is still %s.' % (
                    name, "enabled" if wanted else "disabled"))
    except GatewayError as error:
        if not done:
            raise
        return ("error", "%s, but it was not %s: %s" % (done, word, error), moved_to)
    logger.info("user=%s action=%s type=%s app=%s owner_ns=%s name=%s",
                user, "disable" if wanted else "enable", type_id, app, ns, json.dumps(name))
    message = "%s." % _changed_text(change, label, moved_to, word)
    if unchecked is not None:
        # Not the audit shape: Recent changes shows the line above as Applied, which it was.
        logger.warning("%s %s in %s was %s by %s but could not be read back: %s",
                       type_id, json.dumps(name), app, word, user, CONTROL_RE.sub(" ", str(unchecked)))
        change["unchecked"] = True
        message += (" Saved, but Splunk could not be asked for its new state to check it (%s). "
                    "Reload to see what Splunk holds." % unchecked)
    return ("applied", message, moved_to)


def _changed_text(change, label, moved_to, word):
    """One sentence of what was done: moved, re-permissioned and disabled or enabled."""
    name = change["name"]
    parts = []
    if moved_to:
        parts.append('moved %s "%s" to "%s"' % (label, name, moved_to))
    if change.get("acl_applied"):
        parts.append("changed its permissions" if parts else 'changed the permissions of %s "%s"' % (label, name))
    if word:
        parts.append("%s it" % word if parts else '%s %s "%s"' % (word, label, name))
    text = parts[0] if len(parts) == 1 else "%s and %s" % (", ".join(parts[:-1]), parts[-1])
    return text[0].upper() + text[1:]


def _apply_object(gateway, change, user):
    """Apply one object's move, copy, permissions or delete. (status, message, moved_to)."""
    type_id, ns, app, name = change["type"], change["ns"], change["app"], change["name"]
    label = TYPES[type_id]["label"].lower()
    path = object_path(type_id, ns, app, name)
    try:
        entry = get_in_app(gateway, type_id, ns, app, name)
    except GatewayError as error:
        if error.status == 404:
            return ("error", '"%s" is no longer in "%s": it was moved, renamed or deleted elsewhere. '
                    "Reload to see where it is now." % (name, app), None)
        raise
    links = entry.get("links") or {}
    sharing = as_text((entry.get("acl") or {}).get("sharing")) or "app"

    removable = _is_true((entry.get("acl") or {}).get("removable", True))
    if change["delete"]:
        if "remove" not in links or not removable:
            return ("error", '"%s" ships in the "%s" app\'s default folder, so it cannot be deleted.' % (name, app), None)
        gateway.delete_object(path)
        logger.info("user=%s action=delete type=%s app=%s owner_ns=%s name=%s",
                    user, type_id, app, ns, json.dumps(name))
        return ("applied", 'Deleted %s "%s" from "%s".' % (label, name, app), None)

    wanted = change["disabled"]
    current = _is_true((entry.get("content") or {}).get("disabled", False))
    toggling = wanted is not None and wanted != current
    if toggling:
        # Refused before anything is written, so a change that cannot be
        # completed does not leave half of it done. The links and can_write
        # come from this fresh read, not from what the page showed.
        verb = "disable" if wanted else "enable"
        reason = toggle_block(type_id, links, entry.get("acl"))
        if reason == "no_write":
            return "error", 'Your account cannot %s "%s".' % (verb, name), None
        if reason is not None or verb not in links:
            return ("error", 'Splunk does not offer to %s %s "%s".' % (verb, label, name), None)

    if change["copy_to"]:
        status, message = _copy_one(gateway, change, entry, user)
        if status == "error" or not change["acl"]:
            return status, message, None

    moved_to = None
    if change["move_to"]:
        if "move" not in links or not removable:
            change["copy_instead"] = copy_block(type_id, sharing) is None
            return ("error", '"%s" ships in the "%s" app\'s default folder, so it cannot be moved.%s' % (
                name, app, " Copy it instead." if change["copy_instead"] else ""), None)
        # ``user`` keeps the object in its namespace: the owner's for a
        # private object, nobody's for a shared one (observed: the owner and
        # sharing are kept across the move).
        try:
            gateway.move_object(path, change["move_to"], ns)
        except GatewayError as error:
            # splunkd's own refusal for an object in a default folder, should
            # one reach it: say so in plain words, and let the page offer a copy.
            if "cannot be deleted" not in str(error):
                raise
            change["copy_instead"] = copy_block(type_id, sharing) is None
            return ("error", '"%s" ships in the "%s" app\'s default folder, so splunkd will not move it.%s' % (
                name, app, " Copy it instead." if change["copy_instead"] else ""), None)
        logger.info("user=%s action=move type=%s app=%s to=%s owner_ns=%s name=%s",
                    user, type_id, app, change["move_to"], ns, json.dumps(name))
        moved_to = app = change["move_to"]
        change["now_app"] = moved_to
        path = object_path(type_id, ns, app, name)

    if change["acl"]:
        # Moved or copied already: a refusal now must say that part was done.
        done = _done_text(change, moved_to)
        acl = entry.get("acl") or {}
        if not _is_true(acl.get("can_change_perms", True)):
            message = 'Your account cannot change the permissions of "%s".' % name
            return ("error", message if not done else "%s, but %s" % (
                done, message[0].lower() + message[1:]), moved_to)
        try:
            gateway.set_acl(path, acl_postargs(change["acl"]))
        except GatewayError as error:
            if not done:
                raise
            return ("error", "%s, but %s permissions were not changed: %s" % (
                done, "the original's" if change.get("copied") else "its", error), moved_to)
        change["acl_applied"] = True
        logger.info("user=%s action=acl type=%s app=%s owner_ns=%s name=%s acl=%s",
                    user, type_id, app, ns, json.dumps(name), json.dumps(change["acl"], sort_keys=True))

    if wanted is not None:
        return _toggle_step(gateway, change, user, wanted, toggling, moved_to)

    if change["copy_to"]:
        return ("applied", 'Copied %s "%s" to "%s" and changed the original\'s permissions.' % (
            label, name, change["copy_to"]), None)
    if moved_to and change["acl"]:
        return ("applied", 'Moved %s "%s" to "%s" and changed its permissions.' % (label, name, moved_to), moved_to)
    if moved_to:
        return ("applied", 'Moved %s "%s" to "%s".' % (label, name, moved_to), moved_to)
    return ("applied", 'Changed the permissions of %s "%s".' % (label, name), None)


def submit_changes(gateway, raw_changes, user="unknown", raw_apps=None, raw_app_acls=None):
    """Create the requested apps, apply every change, then change app permissions; report each outcome.

    splunkd has no transaction across objects, so a failure on one does not
    stop the rest; the page keeps the failed ones pending to retry. Apps come
    first so that a change can copy or move an object into one of them. A
    change aimed at an app that could not be created is not attempted. An
    app's own permissions go last: they do not depend on any object, and a
    change that removes the caller's access to an app cannot then get in the
    way of an object change made in the same Apply.
    """
    if raw_apps is not None and not isinstance(raw_apps, list):
        raise EasyAdminError("'apps' must be a list.")
    wants_apps = bool(raw_apps)
    if wants_apps and not can_create_apps({"capabilities": gateway.caller_capabilities()}):
        # splunkd would refuse as well; saying so first creates nothing.
        raise EasyAdminError("Creating apps needs the admin_all_objects or edit_local_apps capability.",
                             status=403)
    specs = parse_new_apps(raw_apps, [a.get("name") or "" for a in gateway.list_apps()]) if wants_apps else []
    # Parsed before anything is written, so a bad request writes nothing.
    acl_specs = parse_app_acls(raw_app_acls)
    changes = parse_changes(raw_changes, allow_empty=wants_apps or bool(acl_specs))
    if not specs and not changes and not acl_specs:
        raise EasyAdminError("There is nothing to apply.")
    app_results = [_create_one(gateway, spec, user) for spec in specs]
    not_created = set(r["name"] for r in app_results if r["status"] != "applied")
    results = []
    # A clone copies the source as the page saw it. The same Apply may move,
    # edit or delete that source, and the clone must neither be refused for
    # that nor copy the edited values, so clones go first (a stable sort).
    # The page finds results by key, so the order of results does not matter.
    changes.sort(key=lambda c: c["clone_as"] is None)
    for change in changes:
        target = change["move_to"] or change["copy_to"]
        if target in not_created:
            results.append({"key": change["key"], "status": "error", "moved_to": None, "copied_to": None,
                            "copy_instead": False, "settings_applied": False, "unchecked": False,
                            "message": '"%s" was not %s: the app "%s" was not created.' % (
                                change["name"], "moved" if change["move_to"] else "copied", target)})
            continue
        try:
            status, message, moved_to = _apply_one(gateway, change, user)
        except GatewayError as error:
            logger.warning("user=%s object=%s change refused: status=%s %s",
                           user, json.dumps(change["key"]), error.status, error)
            status, message, moved_to = "error", '"%s": %s' % (change["name"], error), None
        # copied_to tells the page a copy exists even when a later step of
        # the same change failed, so it stops staging the copy.
        # copy_instead: the move was refused because the object cannot be
        # moved, and it can be copied; the page offers to stage a copy.
        now_key = object_key(change["type"], final_namespace(change), change.get("now_app") or change["app"],
                             change["name"])
        results.append({"key": change["key"], "status": status, "message": message,
                        # Where the object is now, when an earlier step moved it or changed its
                        # sharing and a later one failed: the page re-stages what is left there.
                        "now_key": now_key if now_key != change["key"] else None,
                        "acl_applied": bool(change.get("acl_applied")),
                        "moved_to": moved_to, "copied_to": change["copy_to"] if change.get("copied") else None,
                        "copy_instead": bool(change.get("copy_instead")),
                        # The settings were written even if a later step failed.
                        "settings_applied": bool(change.get("settings_applied")),
                        # Applied, but not read back: the message is a note the page must show.
                        "unchecked": bool(change.get("unchecked"))})
    acl_results = [_apply_app_acl(gateway, spec, user) for spec in acl_specs]
    everything = app_results + results + acl_results
    return {
        "apps": app_results,
        "results": results,
        "app_acls": acl_results,
        "applied": sum(1 for r in everything if r["status"] == "applied"),
        "failed": sum(1 for r in everything if r["status"] == "error"),
        "restart_required": _restart_required(gateway),
    }


def _restart_required(gateway):
    """Whether splunkd now asks for a restart; a failed check never fails the apply."""
    try:
        return bool(gateway.restart_required())
    except GatewayError as error:
        logger.warning("Could not check whether a restart is required: %s", error)
        return False


def extract_document(body):
    """The JSON document a POST carries (the page sends ``{"changes": [...]}``).

    A form body with a ``changes`` field holding that JSON list is accepted
    too, as the role endpoint does, for generic REST clients and live tests.
    """
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    text = (body or "").strip()
    if not text:
        raise EasyAdminError("Request body is empty.")
    try:
        if text.startswith("{"):
            document = json.loads(text)
            if not isinstance(document, dict):
                raise EasyAdminError("Request body must be a JSON object.")
            return document
        fields = parse_qs(text, keep_blank_values=True)
        if "changes" not in fields:
            raise EasyAdminError("Request has no 'changes' field.")
        return {"changes": json.loads(fields["changes"][0])}
    except ValueError:
        raise EasyAdminError("Request body is not valid JSON.")


# A JSON key named export_objects. A string value that merely contains that text has its quotes
# escaped (\"), so it does not match. Linear, literal-prefixed; ~3 ms over 17 MB.
EXPORT_KEY_TEXT = re.compile(r'"export_objects"\s*:')
EXPORT_KEY_BYTES = re.compile(br'"export_objects"\s*:')


def looks_like_export(body):
    """True when a raw POST body (text or bytes, never parsed) has an export_objects key."""
    if isinstance(body, bytes):
        return EXPORT_KEY_BYTES.search(body) is not None
    if isinstance(body, str):
        return EXPORT_KEY_TEXT.search(body) is not None
    return False


def handle_request(method, body, query, gateway, user="unknown"):
    """Route one REST call. Returns ``(http_status, payload)``.

    The payload is JSON-serialisable, except for the two exports, which return a
    core.FileResult: the REST wrapper sends that as the file itself.

    GET without parameters returns the whole model; GET with type, ns, app
    and name returns one object's settings for the details panel. POST
    applies a change list, or, with ``export_objects``, returns an export of
    the selected objects (it changes nothing). Nothing changes state on GET.
    """
    method = (method or "").upper()
    query = query or {}
    try:
        if method == "GET":
            if query.get("export") is not None:
                return 200, export_core.export_app(gateway, query, user)
            if query.get("type") is not None:
                type_id, ns, app, name = parse_object_ref(query, "Object")
                found = get_in_app(gateway, type_id, ns, app, name, full=True)
                return 200, add_explicit(build_details(type_id, found), gateway, type_id, ns, app, name, found)
            return 200, read_model(gateway)
        if method == "POST":
            # The body is not parsed before this check, so the wording follows a cheap look at the
            # raw text for the export key: the person must be told what they did ("Apply" to a
            # person who exported sends them the wrong way). It only picks words, never whether the
            # request is refused; an Apply with a setting named export_objects gets the export words.
            if looks_like_export(body):
                check_request_size(body, user, action="export", lead="Nothing was exported. ",
                                   advice="Export fewer objects at a time.", page="apps")
            else:
                check_request_size(body, user, action="Apply", page="apps")
            document = extract_document(body)
            if "export_objects" in document:
                # Imported here: that module imports this one for the types.
                import easyadmin_objects_export_core as objects_export
                return 200, objects_export.export_objects(gateway, document, user)
            return 200, submit_changes(gateway, document.get("changes"), user=user,
                                       raw_apps=document.get("apps"), raw_app_acls=document.get("app_acls"))
        return 405, error_payload("Method %s is not supported." % method)
    except EasyAdminError as error:
        return error.status, error_payload(str(error))
    except GatewayError as error:
        return error.status, error_payload(str(error))
