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

"""Pure logic behind exporting an app as <app>-<version>.spl or .tgz: no Splunk imports.

Why the app packs its own folder: splunkd's apps/local/<app>/package endpoint
is deprecated. Observed on 10.6.1 it answers "The package action has been
deprecated", writes the file under share/splunk/app_packages (outside etc/)
and Splunk Web cannot serve the result, so a page has no way to download it.
It also gives no choice about ``local``. The rest script therefore reads the
app's folder and this module builds the archive in memory.

Two forms, chosen by the person:

* merged: ``local`` settings are folded into ``default`` and ``local`` is
  gone, the form Splunk itself packages and installs. The one exception is
  the ``[install]`` keys of ``app.conf`` that record this instance's state
  (INSTALL_STATE_KEYS): they are not taken from ``local``, as in ``default``
  they fail AppInspect and would install the app already set up here;
* unmerged: the folder as it is on disk, ``local`` kept as its own folder.

Two more choices, independent of that one:

* contents: everything in the app folder (the default), or configuration
  only: the files under the top-level ``default``, ``local``, ``metadata`` and
  ``lookups`` folders and nothing else (no scripts, ``appserver``, ``lib``,
  README or ``app.manifest``). It exists so an app can still be downloaded
  where a proxy blocks binary downloads. The filter runs before the merge, so
  merging works the same in both;
* format: ``.spl`` (the default) or ``.tgz``. A .spl is already a gzipped tar,
  so the bytes are identical and only the file name's extension differs.

Both leave out symbolic links (the reader skips them), compiled Python and
``passwords.conf``: stored credentials are encrypted with this instance's
splunk.secret, so they cannot be used elsewhere and a download would only
leak them. User-private objects live in etc/users, outside the app folder, so
they are never in the package.

Must remain valid on Python 3.9 as well as 3.13.
"""

import gzip
import io
import logging
import re
import tarfile

import easyadmin_conf_core as conf_core
import easyadmin_core as core
from easyadmin_core import EasyAdminError

logger = logging.getLogger("easyadmin")

# Bounds on what one request reads and packs. The package is held in memory
# three times (raw files, gzip, the response), so these keep a request to a few
# hundred MB at worst. The reader stops at cap + 1 rather than trusting sizes.
MAX_EXPORT_BYTES = 64 * 1024 * 1024
MAX_EXPORT_FILES = 20000

# The app name is only ever compared with the listing of etc/apps; this check
# is the first line, and rejects anything that is not one path segment.
# \Z, not $: "$" also matches before a trailing newline.
APP_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,99}\Z")
VERSION_RE = re.compile(r"^[0-9A-Za-z._+\-]{1,64}\Z")

# The top-level folders a configuration-only package holds (see the docstring).
# The rest script prunes the folder walk to these, so a large bin/ or lib/ does
# not count towards the caps of an export that will not hold it.
CONFIG_FOLDERS = ("default", "local", "metadata", "lookups")
CONTENTS = ("all", "config")
FORMATS = ("spl", "tgz")

# Never exported (see the module docstring), matched by file name in any folder.
LEFT_OUT_NAMES = ("passwords.conf",)

# [install] keys Splunk writes into local/app.conf about this instance. Merged into
# default they would fail AppInspect (is_configured = true, any install_source_*
# checksum) or install the app in this instance's enabled state. The values the
# app's own default/app.conf sets are kept.
INSTALL_STATE_KEYS = ("is_configured", "state", "install_source_checksum", "install_source_local_checksum")

# A fixed time in every member, so the same folder always gives the same bytes.
FIXED_MTIME = 1577836800

# What a .meta file calls its app-wide stanza. parse_conf reads "[]" as the
# default stanza, which would write back as "[default]": a different thing.
_META_ROOT = "__easyadmin_meta_root__"


# ------------------------------------------------------------------ conf text

def serialise_conf(stanzas):
    """Conf text for a list of (stanza, {attr: value}) as parse_conf returns it.

    A value with newlines is a continuation: each line but the last ends in a
    backslash, which is how parse_conf reads it back.
    """
    lines = []
    for name, settings in stanzas:
        lines.append("[%s]" % name)
        for attr, value in settings.items():
            parts = value.split("\n")
            lines.append("%s = %s" % (attr, "\\\n".join(parts)))
        lines.append("")
    return "\n".join(lines)


def _decode(data):
    return data.decode("utf-8", "replace")


def drop_install_state(stanzas):
    """``stanzas`` without the INSTALL_STATE_KEYS of the ``install`` stanza.

    The stanza goes too when that leaves it empty, so no bare header is written.
    The input is not changed.
    """
    result = []
    for name, settings in stanzas:
        if name == "install":
            settings = {key: value for key, value in settings.items() if key not in INSTALL_STATE_KEYS}
            if not settings:
                continue
        result.append((name, settings))
    return result


def merge_conf(default_text, local_text, local_filter=None):
    """Conf text with the local file's settings applied over the default's.

    Local values win key by key, and stanzas only local has are appended, as
    Splunk layers the two files. ``local_filter`` is applied to the parsed
    local stanzas first.
    """
    local = conf_core.parse_conf(local_text)
    if local_filter is not None:
        local = local_filter(local)
    merged = []
    index = {}
    for name, settings in conf_core.parse_conf(default_text) + local:
        if name not in index:
            index[name] = {}
            merged.append((name, index[name]))
        index[name].update(settings)
    return serialise_conf(merged)


def merge_meta(default_text, local_text):
    """merge_conf for .meta files, keeping the app-wide "[]" stanza as "[]"."""
    def mark(text):
        return re.sub(r"(?m)^\[\][ \t]*$", "[%s]" % _META_ROOT, text)
    out = merge_conf(mark(default_text), mark(local_text))
    return out.replace("[%s]" % _META_ROOT, "[]")


# ---------------------------------------------------------------------- plan

def _clean_path(path):
    parts = path.split("/")
    if not path or path.startswith("/") or "\\" in path or "" in parts or "." in parts or ".." in parts:
        raise EasyAdminError("The app has a file name that cannot be packed: %s" % path[:80], status=500)
    return parts


def _is_compiled(path):
    """Compiled Python, which the summary counts instead of naming."""
    return "__pycache__" in path.split("/")[:-1] or path.endswith(".pyc") or path.endswith(".pyo")


def _left_out(path):
    parts = path.split("/")
    return ("__pycache__" in parts or path.endswith(".pyc") or path.endswith(".pyo")
            or parts[-1] in LEFT_OUT_NAMES)


def is_config_path(path):
    """True for a file inside one of CONFIG_FOLDERS (a top-level file is not)."""
    parts = path.split("/")
    return len(parts) > 1 and parts[0] in CONFIG_FOLDERS


def plan_files(entries, merge, config_only=False):
    """The files of the package and the paths left out.

    ``entries`` are (relative path, bytes, mode). Returns ``(files, excluded)``:
    ``files`` maps a path to (bytes, mode), sorted by path in the archive.
    With ``config_only`` the files outside CONFIG_FOLDERS are dropped first and
    are not in ``excluded``, which lists what was held back for safety.
    """
    kept = {}
    excluded = []
    for path, data, mode in entries:
        _clean_path(path)
        if config_only and not is_config_path(path):
            continue
        if _left_out(path):
            excluded.append(path)
            continue
        kept[path] = (data, mode)
    if not merge:
        return kept, sorted(excluded)
    files = {path: value for path, value in kept.items() if not path.startswith("local/")
             and path != "metadata/local.meta"}
    for path in sorted(kept):
        if path == "metadata/local.meta":
            target = "metadata/default.meta"
            merger = merge_meta
        elif path.startswith("local/"):
            target = "default/" + path[len("local/"):]
            merger = merge_conf if path.endswith(".conf") else None
        else:
            continue
        data, mode = kept[path]
        # app.conf is filtered even with no default counterpart: it is rewritten from its settings.
        keep_state = path != "local/app.conf"
        if merger is not None and target in files:
            if keep_state:
                data = merger(_decode(files[target][0]), _decode(data)).encode("utf-8")
            else:
                data = merger(_decode(files[target][0]), _decode(data),
                              local_filter=drop_install_state).encode("utf-8")
            mode = files[target][1]
        elif not keep_state:
            data = serialise_conf(drop_install_state(conf_core.parse_conf(_decode(data)))).encode("utf-8")
        files[target] = (data, mode)
    return files, sorted(excluded)


def package_name(app, files, fmt="spl"):
    """<app>-<version>.<fmt>, the version being the one in effect in app.conf.

    ``files`` maps paths to bytes. Local settings win over default, as they do
    for splunkd. A missing version, or one with characters that would be
    unsafe in a file name, gives <app>.<fmt>.
    """
    settings = {}
    for layer in ("default", "local"):
        data = files.get(layer + "/app.conf")
        if data is None:
            continue
        for stanza, values in conf_core.parse_conf(_decode(data)):
            settings.setdefault(stanza, {}).update(values)
    for stanza in ("launcher", "id"):
        version = (settings.get(stanza) or {}).get("version") or ""
        if VERSION_RE.match(version):
            return "%s-%s.%s" % (app, version, fmt)
        if version:
            break
    return "%s.%s" % (app, fmt)


def check_caps(entries):
    if len(entries) > MAX_EXPORT_FILES:
        raise EasyAdminError("The app has more than %d files, which is more than an export may hold."
                             % MAX_EXPORT_FILES, status=413)
    total = sum(len(data) for _path, data, _mode in entries)
    if total > MAX_EXPORT_BYTES:
        raise EasyAdminError("The app is %s, over the %s an export may hold."
                             % (core.megabytes(total), core.megabytes(MAX_EXPORT_BYTES)), status=413)


def _info(path, mode, size=0, directory=False):
    member = tarfile.TarInfo(path)
    member.mtime = FIXED_MTIME
    member.uid = member.gid = 0
    member.uname = member.gname = ""
    if directory:
        member.type = tarfile.DIRTYPE
        member.mode = 0o755
    else:
        member.size = size
        member.mode = 0o755 if mode & 0o111 else 0o644
    return member


def build_package(app, entries, merge, config_only=False, fmt="spl"):
    """Pack ``entries`` into a gzipped tar. Returns ``(filename, bytes, info)``.

    Every member sits under ``<app>/``. ``info`` has the number of files, the
    paths left out, whether local was merged, the contents and the format.
    """
    entries = list(entries)
    check_caps(entries)
    files, excluded = plan_files(entries, merge, config_only)
    name = package_name(app, {path: data for path, (data, _mode) in files.items()}, fmt)
    folders = set()
    for path in files:
        parts = path.split("/")[:-1]
        for count in range(1, len(parts) + 1):
            folders.add("/".join(parts[:count]))
    raw = io.BytesIO()
    # gzip's own header carries a time; fixing it keeps the bytes repeatable.
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as zipped:
        with tarfile.open(fileobj=zipped, mode="w") as tar:
            tar.addfile(_info(app, 0o755, directory=True))
            for folder in sorted(folders):
                tar.addfile(_info("%s/%s" % (app, folder), 0o755, directory=True))
            for path in sorted(files):
                data, mode = files[path]
                tar.addfile(_info("%s/%s" % (app, path), mode, size=len(data)), io.BytesIO(data))
    return name, raw.getvalue(), {"files": len(files), "excluded": excluded, "merged": bool(merge),
                                         "config_only": bool(config_only), "format": fmt}


# --------------------------------------------------------------------- request

def parse_export_query(query):
    """(app, merge, config_only, format) from the GET parameters, or a 400."""
    app = query.get("export")
    if not isinstance(app, str) or not APP_NAME_RE.match(app):
        raise EasyAdminError("Choose an app to export.", status=400)
    merge = query.get("merge", "1")
    if merge not in ("0", "1"):
        raise EasyAdminError("merge must be 0 or 1.", status=400)
    contents = query.get("contents", "all")
    if contents not in CONTENTS:
        raise EasyAdminError("contents must be all or config.", status=400)
    fmt = query.get("format", "spl")
    if fmt not in FORMATS:
        raise EasyAdminError("format must be spl or tgz.", status=400)
    return app, merge == "1", contents == "config", fmt


def export_app(gateway, query, user="unknown"):
    """The archive for one export as a core.FileResult, or an error with its status.

    Refused without admin_all_objects: the files are read from disk, which
    bypasses splunkd's per-object permissions, and ``local`` can hold any
    setting. The capability comes from splunkd with the caller's own token.
    """
    if "admin_all_objects" not in gateway.caller_capabilities():
        raise EasyAdminError("Exporting an app needs the admin_all_objects capability, as it reads the app's files.",
                             status=403)
    app, merge, config_only, fmt = parse_export_query(query)
    # Only the constant's folders are ever passed on, never a name from the request.
    entries = gateway.read_app_files(app, folders=CONFIG_FOLDERS) if config_only else gateway.read_app_files(app)
    name, package, info = build_package(app, entries, merge, config_only, fmt)
    contents = "config" if config_only else "all"
    logger.info("User %s exported app %s: merged=%s contents=%s format=%s files=%d bytes=%d left_out=%d",
                user, app, info["merged"], contents, fmt, info["files"], len(package), len(info["excluded"]))
    # Compiled Python is only counted: an installed app has dozens, and the
    # summary travels in a response header.
    compiled = [path for path in info["excluded"] if _is_compiled(path)]
    summary = {"filename": name, "bytes": len(package), "files": info["files"], "merged": info["merged"],
               "contents": contents, "format": fmt,
               "excluded": [path for path in info["excluded"] if not _is_compiled(path)],
               "excluded_compiled": len(compiled)}
    return core.FileResult(name, package, "application/gzip", summary)
