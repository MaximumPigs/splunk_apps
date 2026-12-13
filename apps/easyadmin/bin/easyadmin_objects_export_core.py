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

"""Pure logic behind exporting selected knowledge objects as .conf files: no Splunk imports.

What is exported (the owner's decisions on #149):

* the download is always one .zip laid out as Splunk lays out an app, a folder
  per app (``search/local/savedsearches.conf``), even for a single file;
* a stanza-kept object (saved search, macro, event type...) is its stanza from
  its .conf file; a props-based object (extraction, alias, calculated field,
  automatic lookup, source type renaming) is its stanza header plus that one
  line only, as the stanza is shared with other objects; dashboards,
  navigation menus and prebuilt panels are their XML files, a data model is
  its stanza plus its JSON definition, a lookup table file is the file;
* "local only" is the layer the page writes edits to: the app's ``local``
  folder, the owner's ``etc/users/<owner>/<app>/local`` for a private object,
  ``etc/system/local`` for the system. An object with nothing in that layer
  has its ``default`` config exported instead and is reported in
  ``from_default`` so the page can warn;
* "merged" is the object's own stanza from ``default`` overlaid by ``local``
  (and the owner's folder), the higher layer winning, written under
  ``default/`` as Splunk packages an app. Nothing is inherited from the
  ``[default]`` stanza or from etc/system/default, so it is the same set of
  settings as the details panel shows without "Show all";
* permissions (optional) are the object's entries of ``metadata/*.meta``.

Why files are read and not REST: splunkd reports only the merged value of
every setting, never which layer set it (pattern conf-precedence-from-files).
The same gate as the app export applies (``admin_all_objects``), because
reading files bypasses splunkd's per-object permissions. Values are not
masked, as in the app export: the point is a file that can be used elsewhere.
Staged edits that have not been applied are not in the files, so not exported.

The request is a POST because up to MAX_EXPORT_OBJECTS references do not fit a
query string; it changes nothing on the server.

Must remain valid on Python 3.9 as well as 3.13.
"""

import io
import logging
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor

try:  # Python 3
    from urllib.parse import unquote
except ImportError:  # pragma: no cover - Splunk no longer ships Python 2
    from urllib import unquote

import easyadmin_apps_core as apps_core
import easyadmin_conf_core as conf_core
import easyadmin_core as core
import easyadmin_export_core as export_core
from easyadmin_core import EasyAdminError, GatewayError, as_text

logger = logging.getLogger("easyadmin")

MODES = ("local", "merged")
FILE_MODES = ("bundle", "each")
MAX_EXPORT_OBJECTS = apps_core.MAX_CHANGES

# Every member has the same time, so the same selection always gives the same bytes.
FIXED_DATE = (2020, 1, 1, 0, 0, 0)

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]")
MAX_FILE_NAME_PART = 100

# What a request needs of the caller, worded as the app export words it.
NEEDS_CAPABILITY = ("Exporting knowledge objects needs the admin_all_objects capability, as it reads the app's files.")

# The folder under data/ a file type lives in, by the reader's ``kind``.
_FILE_FOLDERS = {"views": "data/ui/views", "nav": "data/ui/nav", "panels": "data/ui/panels",
                 "models": "data/models"}
_FILE_SUFFIX = {"views": ".xml", "nav": ".xml", "panels": ".xml", "models": ".json"}

# type id -> how the object is exported:
#   conf: the .conf its stanza is in (None for a file-only type)
#   kind: the reader's file kind (views, nav, panels, models) or None
#   meta: the prefix of its metadata stanza (``macros/<name>``)
# lookupfile has neither conf nor kind: it is read by read_lookup_file.
RULES = {}
for _type_id, _conf in apps_core.STANZA_CONFS.items():
    RULES[_type_id] = {"conf": _conf, "kind": None, "meta": _conf}
for _type_id in apps_core.PROPS_TYPES:
    RULES[_type_id] = {"conf": apps_core.PROPS_CONF, "kind": None, "meta": apps_core.PROPS_CONF}
RULES["view"] = {"conf": None, "kind": "views", "meta": "views"}
RULES["nav"] = {"conf": None, "kind": "nav", "meta": "nav"}
RULES["panel"] = {"conf": None, "kind": "panels", "meta": "panels"}
RULES["datamodel"]["kind"] = "models"
RULES["lookupfile"] = {"conf": None, "kind": None, "meta": "lookups"}
del _type_id, _conf


# --------------------------------------------------------------------- request

def parse_export_request(document):
    """(objects, mode, files, permissions) from the POST document, or a 400.

    ``objects`` are (type, ns, app, name) tuples, duplicates dropped, in order.
    """
    raw = document.get("export_objects")
    if not isinstance(raw, list) or not raw:
        raise EasyAdminError("Choose at least one object to export.", status=400)
    if len(raw) > MAX_EXPORT_OBJECTS:
        raise EasyAdminError("One export can hold at most %d objects: %d were selected."
                             % (MAX_EXPORT_OBJECTS, len(raw)), status=400)
    objects = []
    seen = set()
    for item in raw:
        ref = apps_core.parse_object_ref(item, "Export object")
        if ref not in seen:
            seen.add(ref)
            objects.append(ref)
    mode = document.get("mode", "local")
    if mode not in MODES:
        raise EasyAdminError("mode must be local or merged.", status=400)
    files = document.get("files", "bundle")
    if files not in FILE_MODES:
        raise EasyAdminError("files must be bundle or each.", status=400)
    permissions = document.get("permissions", False)
    if not isinstance(permissions, bool):
        raise EasyAdminError("permissions must be true or false.", status=400)
    return objects, mode, files, permissions


# ------------------------------------------------------------------- resolving

def resolve_objects(gateway, refs):
    """({key: (obj, entry)}, {type: why it could not be listed}) for the requested objects.

    Each distinct type is listed once, with the caller's own token, rather
    than each object fetched: a selection can hold hundreds. Objects are
    matched by key, so nothing in the request but a name that splunkd listed
    ever reaches a file path (a namespaced GET would also return objects the
    caller can only see, lesson splunkd-namespace-get-returns-visible-objects).
    Props-based types are listed in full: the stanza and line are in content.
    """
    wanted = sorted(set(ref[0] for ref in refs), key=list(apps_core.TYPES).index)

    def list_type(type_id):
        endpoint = apps_core.TYPES[type_id]["endpoint"]
        try:
            if type_id in apps_core.PROPS_TYPES:
                return type_id, gateway.list_objects_full(endpoint), None
            return type_id, gateway.list_objects(endpoint), None
        except GatewayError as error:
            return type_id, None, str(error)

    found = {}
    failures = {}
    with ThreadPoolExecutor(max_workers=apps_core.MAX_PARALLEL_LISTS) as pool:
        for type_id, entries, failure in [f.result() for f in [pool.submit(list_type, t) for t in wanted]]:
            if failure is not None:
                failures[type_id] = failure
                continue
            for item in entries:
                obj = apps_core.build_object(type_id, item)
                found[obj["key"]] = (obj, item)
    return found, failures


def _props_target(type_id, item):
    """(stanza, attribute) of a props-based object, or None.

    A source type renaming is the ``rename`` line of the stanza; splunkd
    reports its stanza and value but no attribute.
    """
    target = apps_core.own_setting_target(type_id, item, as_text(item.get("name")))
    if target is not None:
        return target[1], target[2]
    if type_id == "sourcetyperename":
        stanza = as_text((item.get("content") or {}).get("stanza"))
        if stanza:
            return stanza, "rename"
    return None


# --------------------------------------------------------------------- layers

def _write_layer(obj):
    """The layer the page writes this object's edits to, and the owner's name or None."""
    if obj["sharing"] == "user":
        return "user", obj["ns"]
    return "local", None


def _stanza_values(files, layers, stanza, only):
    """{setting: value} for one stanza from the named layers, later layers winning."""
    history = apps_core._own_history({k: v for k, v in files.items() if k in layers}, stanza, only)
    return dict((attr, entries[-1][1]) for attr, entries in history.items())


def _stored_stanza(type_id, files, name):
    """The stanza name as the files hold it.

    tags.conf stores a tag's stanza percent-encoded (``eventtype=cim%3Aaudit_account``
    for the tag REST names ``eventtype=cim:audit_account``, observed on 10.6.1), so
    a tag falls back to the stanza that decodes to its name, and is written as stored.
    """
    if type_id != "tag":
        return name
    found = None
    for text in files.values():
        for stanza_name, _settings in conf_core.parse_conf(text):
            if stanza_name == name:
                return name
            if found is None and unquote(stanza_name) == name:
                found = stanza_name
    return found or name


def _conf_pieces(obj, conf, stanza, only, files, mode):
    """(settings, folder, fell_back) for the stanza part of an object, or None if no file has it.

    ``folder`` is where the file goes: ``local``/``default`` below the app, or
    ``users`` for a private object (see _folder).
    """
    layer, _owner = _write_layer(obj)
    private = layer == "user"
    if mode == "merged":
        layers = ("default", "local", "user") if private else ("default", "local")
        values = _stanza_values(files, layers, stanza, only)
        if values:
            return values, ("user" if private else "default"), False
        return None
    values = _stanza_values(files, (layer,), stanza, only)
    if values:
        return values, layer, False
    values = _stanza_values(files, ("default",), stanza, only)
    if values:
        return values, "default", True
    return None


def _file_pieces(obj, layers, mode):
    """(bytes, folder, fell_back) for a file part ({layer: bytes} from the reader), or None."""
    layer, _owner = _write_layer(obj)
    private = layer == "user"
    if mode == "merged":
        order = ("user", "local", "default") if private else ("local", "default")
        for name in order:
            if layers.get(name) is not None:
                return layers[name], ("user" if private else "default"), False
        return None
    if layers.get(layer) is not None:
        return layers[layer], layer, False
    if layers.get("default") is not None:
        return layers["default"], "default", True
    return None


def _folder(obj, where):
    """The zip folder for ``where`` (local, default, user): see the module docstring."""
    app = obj["app"]
    if where == "user":
        return "users/%s/%s/local" % (obj["ns"], app)
    return "%s/%s" % (app, where)


def _base(obj):
    """The folder a lookup file or meta file sits next to: <app> or users/<owner>/<app>."""
    return ("users/%s/%s" % (obj["ns"], obj["app"])) if obj["sharing"] == "user" else obj["app"]


# ------------------------------------------------------------- permissions

def _meta_matches(stanza_name, prefix, name, props_target):
    """True when a .meta stanza names this object.

    Splunk percent-encodes names in .meta stanzas but this is not relied on:
    the stanza is split on the first ``/`` and the rest decoded, so both
    ``macros/a%20b`` and ``macros/a b`` match.
    """
    head, _slash, rest = stanza_name.partition("/")
    if head != prefix or not rest:
        return False
    if props_target is not None:
        stanza, attribute = props_target
        middle, _slash, last = rest.rpartition("/")
        return unquote(last) == attribute and unquote(middle) == stanza
    return unquote(rest) == name


def _meta_entry(texts, layers, prefix, name, props_target):
    """(stanza name as in the file, merged settings) over ``layers``, or None."""
    found = None
    merged = {}
    for layer in layers:
        text = texts.get(layer)
        if text is None:
            continue
        for stanza_name, settings in conf_core.parse_conf(text):
            if _meta_matches(stanza_name, prefix, name, props_target):
                found = stanza_name
                merged.update(settings)
    if found is None or not merged:
        return None
    return found, merged


# -------------------------------------------------------------------- safe name

def _safe_name(name):
    return _SAFE_NAME_RE.sub("_", name)[:MAX_FILE_NAME_PART] or "_"


# ----------------------------------------------------------------- the export

class _Plan(object):
    """What the zip will hold, built object by object."""

    def __init__(self, file_mode):
        self.file_mode = file_mode
        self.stanzas = {}      # zip path -> {stanza: {attr: value}} (bundle)
        self.order = {}        # zip path -> [stanza order]
        self.raw = {}          # zip path -> bytes
        self.meta = {}         # zip path -> {stanza: {attr: value}}
        self._seen = set()
        self._taken = set()    # lower-case paths in use

    def add_stanza(self, folder, conf, stanza, settings, label, identity):
        if identity in self._seen:
            return
        self._seen.add(identity)
        if self.file_mode == "bundle":
            path = "%s/%s.conf" % (folder, conf)
        else:
            path = self._unique("%s/%s_%s" % (folder, conf, _safe_name(label)), ".conf")
        target = self.stanzas.setdefault(path, {})
        target.setdefault(stanza, {}).update(settings)

    def add_file(self, path, data):
        if path.lower() in self._taken and path not in self.raw:
            return
        self._taken.add(path.lower())
        self.raw[path] = data

    def add_meta(self, path, stanza, settings):
        self.meta.setdefault(path, {}).setdefault(stanza, {}).update(settings)

    def _unique(self, stem, suffix):
        # Compared case-insensitively: Windows and macOS unpack case-insensitively.
        path, count = stem + suffix, 1
        while path.lower() in self._taken:
            count += 1
            path = "%s_%d%s" % (stem, count, suffix)
        self._taken.add(path.lower())
        return path

    def files(self):
        out = dict(self.raw)
        for path, stanzas in list(self.stanzas.items()) + list(self.meta.items()):
            out[path] = export_core.serialise_conf(list(stanzas.items())).encode("utf-8")
        return out


def _export_one(gateway, plan, obj, item, mode, permissions, cache):
    """Add one object to the plan. Returns (fell_back, why_not): why_not is None on success."""
    type_id = obj["type"]
    rule = RULES[type_id]
    owner = obj["ns"] if obj["sharing"] == "user" else None
    app = obj["app"]
    fell_back = False
    exported = False
    label = obj["name"]
    if rule["conf"] is not None:
        if type_id in apps_core.PROPS_TYPES:
            target = _props_target(type_id, item)
            if target is None:
                return False, "splunkd did not report which line of its props.conf stanza it is"
            stanza, only = target
        else:
            stanza, only = obj["name"], None
        conf_key = (rule["conf"], app, owner)
        if conf_key not in cache:
            cache[conf_key] = gateway.read_own_conf(rule["conf"], app, owner)
        stanza = _stored_stanza(type_id, cache[conf_key], stanza)
        piece = _conf_pieces(obj, rule["conf"], stanza, only, cache[conf_key], mode)
        if piece is not None:
            settings, where, back = piece
            plan.add_stanza(_folder(obj, where), rule["conf"], stanza, settings, label,
                            (rule["conf"], app, owner, stanza, only, where))
            exported = True
            fell_back = fell_back or back
    if rule["kind"] is not None:
        kind = rule["kind"]
        filename = obj["name"] + _FILE_SUFFIX[kind]
        file_key = (app, owner, kind, filename)
        if file_key not in cache:
            cache[file_key] = gateway.read_object_file(app, owner, kind, filename)
        piece = _file_pieces(obj, cache[file_key], mode)
        if piece is not None:
            data, where, back = piece
            plan.add_file("%s/%s/%s" % (_folder(obj, where), _FILE_FOLDERS[kind], filename), data)
            exported = True
            fell_back = fell_back or back
    if type_id == "lookupfile":
        data = gateway.read_lookup_file(app, owner, obj["name"])
        if data is not None:
            plan.add_file("%s/lookups/%s" % (_base(obj), obj["name"]), data)
            exported = True
    if not exported:
        return False, "no settings or file found for it in its app's files"
    if permissions:
        _add_permissions(gateway, plan, obj, item, mode, cache)
    return fell_back, None


def _add_permissions(gateway, plan, obj, item, mode, cache):
    owner = obj["ns"] if obj["sharing"] == "user" else None
    key = ("meta", obj["app"], owner)
    if key not in cache:
        cache[key] = gateway.read_own_meta(obj["app"], owner)
    texts = cache[key]
    rule = RULES[obj["type"]]
    props_target = _props_target(obj["type"], item) if obj["type"] in apps_core.PROPS_TYPES else None
    if obj["sharing"] == "user":
        entry = _meta_entry(texts, ("user",), rule["meta"], obj["name"], props_target)
        target = "%s/metadata/local.meta" % _base(obj)
    elif mode == "merged":
        entry = _meta_entry(texts, ("default", "local"), rule["meta"], obj["name"], props_target)
        target = "%s/metadata/default.meta" % obj["app"]
    else:
        entry = _meta_entry(texts, ("local",), rule["meta"], obj["name"], props_target)
        target = "%s/metadata/local.meta" % obj["app"]
        if entry is None:
            entry = _meta_entry(texts, ("default",), rule["meta"], obj["name"], props_target)
            target = "%s/metadata/default.meta" % obj["app"]
    if entry is not None:
        plan.add_meta(target, entry[0], entry[1])


def build_zip(files):
    """The zip of {path: bytes}: sorted, fixed times, every path checked."""
    for path in files:
        export_core._clean_path(path)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[path])
    return out.getvalue()


def _filename(objects):
    # The app name is whatever splunkd listed; one the download header would
    # refuse (core.FILENAME_RE) gives the plain name rather than a failed export.
    apps_in = set(obj[2] for obj in objects)
    if len(apps_in) == 1:
        name = "%s-knowledge-objects.zip" % next(iter(apps_in))
        if core.FILENAME_RE.match(name):
            return name
    return "knowledge-objects.zip"


def _type_order(ref):
    return (list(apps_core.TYPES).index(ref[0]), ref[2], ref[1], ref[3])


def export_objects(gateway, document, user="unknown"):
    """One export as a core.FileResult (see the module docstring), or an error with its status."""
    if "admin_all_objects" not in gateway.caller_capabilities():
        raise EasyAdminError(NEEDS_CAPABILITY, status=403)
    refs, mode, file_mode, permissions = parse_export_request(document)
    found, failures = resolve_objects(gateway, refs)
    plan = _Plan(file_mode)
    cache = {}
    from_default = []
    not_exported = []
    exported = []
    for ref in sorted(refs, key=_type_order):
        type_id, ns, app, name = ref
        label = {"type": type_id, "name": name, "app": app}
        if type_id in failures:
            not_exported.append(dict(label, reason=failures[type_id]))
            continue
        key = apps_core.object_key(*ref)
        if key not in found:
            not_exported.append(dict(label, reason="Splunk did not list it (deleted, moved, or not visible to you)."))
            continue
        obj, item = found[key]
        fell_back, why_not = _export_one(gateway, plan, obj, item, mode, permissions, cache)
        if why_not is not None:
            not_exported.append(dict(label, reason=why_not[0].upper() + why_not[1:] + "."))
            continue
        exported.append(ref)
        if fell_back:
            from_default.append(label)
    if not exported:
        reasons = "; ".join("%s: %s" % (n["name"], n["reason"]) for n in not_exported[:5])
        raise EasyAdminError("Nothing could be exported. %s" % reasons, status=400)
    files = plan.files()
    total = sum(len(data) for data in files.values())
    if total > export_core.MAX_EXPORT_BYTES:
        raise EasyAdminError("The selection is %s, over the %s an export may hold."
                             % (core.megabytes(total), core.megabytes(export_core.MAX_EXPORT_BYTES)),
                             status=413)
    archive = build_zip(files)
    logger.info("User %s exported knowledge objects: objects=%d mode=%s files=%s permissions=%s bytes=%d "
                "from_default=%d not_exported=%d", user, len(exported), mode, file_mode, permissions, len(archive),
                len(from_default), len(not_exported))
    name = _filename(exported)
    summary = {"filename": name, "bytes": len(archive), "raw_bytes": total, "files": len(files),
               "objects": len(exported), "mode": mode, "file_mode": file_mode, "permissions": permissions,
               "from_default": from_default, "not_exported": not_exported}
    return core.FileResult(name, archive, "application/zip", summary)
