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

"""Pure logic for Easy Admin role management.

Nothing here imports from Splunk, so all of it is unit tested without a Splunk
install. Everything that talks to splunkd goes through a *gateway* object the
caller supplies (see easyadmin_rest.SplunkdGateway); tests pass a fake one.

A gateway provides:

    list_roles()            -> [{"name": str, "content": dict}, ...]
    list_indexes()          -> [{"name": str, "content": dict}, ...]
    list_capabilities()     -> [str, ...]   every capability splunkd defines
    current_context()       -> {"capabilities": [...], "roles": [...]}
    caller_capabilities()   -> [str, ...]   the caller's capabilities alone (one request)
    list_users()            -> [{"name": str, "content": {"roles": [...]}}, ...]
                               (asked only when the caller holds edit_user)
    get_role(name)          -> content dict of one role
    update_role(name, {field: [value, ...] or "value"})
    create_role(name, {field: [value, ...] or "value"})

and raises GatewayError when splunkd refuses a call.

The page has two kinds of tab:

* matrix tabs: multi-valued attributes, one checkbox per role and item. A
  change grants or revokes one item and is applied as a delta.
* settings tabs: one editable value per role and attribute. A change carries
  the value the page loaded; it is refused if the role has changed since.

Must remain valid on Python 3.9 as well as 3.13: no match statements, no
"X | Y" annotations.
"""

import json
import logging
import re
import time
from collections import OrderedDict

try:  # Python 3
    from urllib.parse import parse_qs, quote
except ImportError:  # pragma: no cover - Splunk no longer ships Python 2
    from urllib import quote
    from urlparse import parse_qs

logger = logging.getLogger("easyadmin")


class AuditFormatter(logging.Formatter):
    """easyadmin.log's line format, with a time that does not depend on who made the request.

    splunkd runs each request in the requesting user's time zone, so ``%(asctime)s`` (local time)
    wrote an administrator's lines on that user's clock: an account set to Australia/Sydney logged
    11 hours ahead of every other line, Splunk indexed those lines in the future, and Recent changes
    and every search up to "now" left them out (observed on 10.6.1). The time is UTC with its offset
    stated, so Splunk reads it right on a host in any zone. The offset is attached to the time and
    not a token of its own: every expression in props.conf skips the date and time as two words.
    """

    def formatTime(self, record, datefmt=None):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(record.created))
        return "%s,%03d+0000" % (stamp, min(int(record.msecs), 999))

    def format(self, record):
        # Splunk's own words are logged, and JSON can carry a lone surrogate in them. The file cannot
        # be written with one, and the handler would drop the whole audit line: it becomes "?".
        line = super(AuditFormatter, self).format(record)
        return line.encode("utf-8", "replace").decode("utf-8")

# ---------------------------------------------------------------- the tabs
#
# The app changes only what Splunk Web's own role editor (Settings > Roles >
# Edit Role) can change: an administrator must never be able to do more here
# than there. The list below was observed in that editor on 10.6.1, tab by tab
# (see the README's "What the page edits" table). Attribute names are splunkd's
# authorization/roles fields; each column also shows the name, so nothing is
# hidden behind a paraphrase. The labels follow the editor's wording.

MATRIX_TABS = (
    {
        "id": "indexes",
        "label": "Indexes",
        "columns": "indexes",
        # Index attributes accept * wildcards, which the page explains.
        "wildcards": True,
        "fields": (
            # The editor's "Included" and "Default" columns. Kept short: the
            # Show selector also shows the attribute name and is not wide.
            ("srchIndexesAllowed", "Included"),
            ("srchIndexesDefault", "Default"),
        ),
    },
    {
        "id": "capabilities",
        "label": "Capabilities",
        "columns": "capabilities",
        "wildcards": False,
        "fields": (("capabilities", "Capabilities"),),
    },
    {
        "id": "inheritance",
        "label": "Inheritance",
        "columns": "roles",
        "wildcards": False,
        "fields": (("imported_roles", "Inherits from roles"),),
    },
)

# kind: "int" (whole number; the range is per field, see whole_number_range),
# "text" (any string, may be empty), "app" (the name of an app the caller can
# see, or empty) or "list" (several values, edited comma-separated).
SETTINGS_TABS = (
    {
        "id": "providers",
        "label": "Providers",
        "fields": (
            # The editor's "Included" and "Default" columns for federated
            # providers; a new role gets * in both.
            ("srchFederatedProvidersAllowed", "Included federated providers", "list"),
            ("srchFederatedProvidersDefault", "Default federated providers", "list"),
        ),
    },
    {
        "id": "restrictions",
        "label": "Restrictions",
        "fields": (
            ("srchFilter", "Search filter", "text"),
        ),
    },
    {
        "id": "resources",
        "label": "Resources",
        # Both observed in the 10.6.1 editor: its Resources tab says "Enter 0
        # for no search job limits", and shows a time field holding -1 (what
        # a new role gets) as "Unset".
        "note": "A search job limit of 0 means no limit. A time limit of -1 is unset.",
        "fields": (
            ("defaultApp", "Default app", "app"),
            ("cumulativeSrchJobsQuota", "Standard role search limit", "int"),
            ("cumulativeRTSrchJobsQuota", "Real-time role search limit", "int"),
            ("srchJobsQuota", "Standard user search limit", "int"),
            ("rtSrchJobsQuota", "Real-time user search limit", "int"),
            ("srchTimeWin", "Role search time window limit (seconds)", "int"),
            ("srchTimeEarliest", "Earliest searchable event time (seconds)", "int"),
            # The editor's section is "Disk space limit"; its field label
            # ("Standard search limit") reads like a job count out of context.
            ("srchDiskQuota", "Disk space limit (MB)", "int"),
        ),
    },
)

MATRIX_FIELDS = OrderedDict(
    (name, tab) for tab in MATRIX_TABS for name, _label in tab["fields"])
SETTING_KINDS = OrderedDict(
    (name, kind) for tab in SETTINGS_TABS for name, _label, kind in tab["fields"])

# Holding either capability lets a user edit roles. Splunk Cloud administrators
# (sc_admin) have edit_roles_grantable rather than edit_roles.
EDIT_CAPABILITIES = ("edit_roles", "edit_roles_grantable")

# Without edit_user splunkd lists only the caller's own user (README, observed on 10.6.1), so a
# count made from that list would be wrong. The page asks for the users only when the caller holds
# the capability, and says "not shown" otherwise.
LIST_USERS_CAPABILITY = "edit_user"

# The hover list of who holds a role. The count is always exact; the names are cut so a role held
# by thousands of users cannot make a huge payload or tooltip. User management has the full list.
MAX_HOLDER_NAMES = 50

# One submit carries the whole page's pending edits. The cap only stops a
# runaway or hostile payload from making the handler issue unbounded writes.
MAX_CHANGES = 5000

# Values in one list setting (the Providers tab). Far above any real provider
# list; it bounds the work done per change. Before this cap a 40,000-value list
# kept the handler busy for 4.9 s on the live box, from any signed-in user.
MAX_LIST_VALUES = 1000

# The whole POST body of one save, in UTF-8 bytes. Splunk Web passed 64 MB
# bodies through to the handler in a probe and splunkd's own
# max_content_length is 2 GB, so the app sets its own backstop. The role page
# and the app management page (easyadmin_apps_core) share it, so they cannot
# drift apart.
MAX_REQUEST_BYTES = 16 * 1024 * 1024

# Longest single name or value accepted in a change. This bounds what gets
# logged and forwarded; splunkd applies its own, tighter limits.
MAX_VALUE_LENGTH = 4096

# A new role's name. Splunk itself accepts spaces, commas, slashes, accents and names of
# thousands of characters, and quietly lower-cases capitals (observed on 10.6.1). Such names
# break lists and paths and a typed "Analyst" turning into "analyst" is a surprise, so this
# app takes the plain subset. The page checks the same rule as it is typed (an asset test
# keeps the two equal). Names are still quoted wherever they go into a path.
ROLE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*\Z")
MAX_ROLE_NAME = 100

# New roles in one save. Creating a role is cheap, and a clone per team can pass 20.
MAX_NEW_ROLES = 100

# Roles deleted in one save. Each is one DELETE plus the checks before it, so the cap bounds the work.
MAX_DELETE_ROLES = 100

# How many names of users who hold only a role go into a refusal's text.
MAX_REFUSAL_NAMES = 5

# The attributes a clone takes from its source that the page does not show. An allow-list, not
# "every key splunkd returns": that would include the derived imported_* and *.implicit_deny_list
# values. The browser never sends these; the server reads them from the source at save time with
# the caller's own session, so splunkd decides whether the caller may set them. Observed on
# 10.6.1: an empty federatedProviders is refused even for admin, so only non-empty values are
# copied.
CLONE_COPIES = (
    "srchIndexesDisallowed", "deleteIndexesAllowed", "grantable_roles", "queuedSearchQuota",
    "srchMinScheduleInterval", "srchAllowAdvancedCron", "kvstore_create.deny_list",
    "kvstore_update.deny_list", "kvstore_delete.deny_list", "federatedProviders",
    "fieldFilterExemption",
)

# What a role created with no attributes holds for the CLONE_COPIES that have a default. Observed on
# 10.6.1 (a role created bare, then read back; the live test checks it again): a clone's copy of
# these values cannot be what splunkd refused, so a refusal lists them last. Not read from splunkd's
# [default] authorize stanza on each refusal: that is one more request, which a grant-only user may
# not be allowed to make, just to word an error.
NEW_ROLE_DEFAULTS = {
    "queuedSearchQuota": "0", "srchMinScheduleInterval": "0", "srchAllowAdvancedCron": "1",
}

INT_RE = re.compile(r"^-?[0-9]+$")

# The largest whole number the app saves, either way. Observed on the dev
# Splunk: a value above 2**53 does not read back as written (9007199254740993
# came back as ...992), while 2**53 - 1 reads back exactly. It is also the
# largest number a browser holds exactly, so the page can check it too.
MAX_WHOLE_NUMBER = 2 ** 53 - 1

# splunkd refuses a negative value for these, "-0" included ("... must be a
# non-negative integer", observed), and refuses that role's whole update. The
# two time fields are signed: -1 means unset.
NON_NEGATIVE_FIELDS = frozenset((
    "cumulativeSrchJobsQuota", "cumulativeRTSrchJobsQuota", "srchJobsQuota",
    "rtSrchJobsQuota", "srchDiskQuota"))


def whole_number_range(field):
    """The (minimum, maximum) a whole-number setting may be saved with."""
    return (0 if field in NON_NEGATIVE_FIELDS else -MAX_WHOLE_NUMBER, MAX_WHOLE_NUMBER)


class EasyAdminError(Exception):
    """A request this app rejects itself, before anything reaches splunkd."""

    def __init__(self, message, status=400):
        super(EasyAdminError, self).__init__(message)
        self.status = status


class GatewayError(Exception):
    """splunkd refused or failed a call made on the user's behalf."""

    def __init__(self, message, status=502):
        super(GatewayError, self).__init__(message)
        self.status = status


def plain_refusal(text):
    """splunkd's refusal without the internal URL its client library appends.

    splunk.rest raises "[HTTP 403] Client is not authorized to perform requested action;
    https://127.0.0.1:8089/services/authorization/roles?output_mode=json" (observed on 10.6.1):
    the reason is for the person, the address of the management port is not.
    """
    text = str(text)
    # Not a regex: a crafted run of "; http://" pieces must not make this slow.
    cut = text.rfind("; http")
    tail = text[cut + 2:].strip() if cut != -1 else ""
    if cut != -1 and (tail.startswith("http://") or tail.startswith("https://")) \
            and not any(char.isspace() for char in tail):
        return text[:cut]
    return text


def is_encodable(text):
    """False for text holding half a surrogate pair, which JSON can carry ("\\ud800").

    It cannot be written as UTF-8, so it can be neither quoted into a splunkd path nor sent.
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def refuse_unencodable(text, what):
    """Raise EasyAdminError when ``text`` holds half a surrogate pair. ``what`` names it: the value
    itself is not repeated."""
    if not is_encodable(text):
        raise EasyAdminError("%s contains a character that is not valid text." % what)


def path_part(text):
    """``text`` as one segment of a splunkd path; the only place this app quotes one.

    Names are checked before a save starts, so half a surrogate pair here is a bug or came from
    splunkd. It is a GatewayError because a save may be under way, and the loops that save row by row
    catch nothing else: the other rows keep their results.
    """
    if not is_encodable(text):
        raise GatewayError("a name holds a character that is not valid text, so Splunk was not asked",
                           status=400)
    return quote(text, safe="")


def as_list(value):
    """Normalise a multi-valued REST field to a list of non-empty strings.

    splunkd returns a list for a multi-valued attribute with several values,
    but a bare string when it has one (observed: imported_roles = "user"), and
    an unset attribute can arrive as None, "" or be absent altogether.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item is not None and str(item) != ""]
    text = str(value)
    return [text] if text else []


def as_text(value):
    """Normalise a single-valued REST field to a string ("" when unset)."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        # A scalar attribute should never be a list; join rather than lose data.
        return ",".join(as_list(value))
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def is_wildcard(name):
    return "*" in name


def pattern_matches(pattern, item):
    """True when a role's index entry covers ``item``.

    Mirrors how Splunk reads srchIndexesAllowed: ``*`` is the only wildcard,
    and a pattern that does not itself start with an underscore never matches
    an internal index. That is why roles carry ``*`` and ``_*`` separately.
    """
    if not is_wildcard(pattern):
        return pattern == item
    if item.startswith("_") and not pattern.startswith("_"):
        return False
    regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    return re.match("^%s$" % regex, item) is not None


def _is_true(value):
    """splunkd JSON booleans arrive as bool, 0/1 or "0"/"1" depending on field."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "t", "yes")


# ------------------------------------------------------------------ reading

def _column(name, kind, internal=False, disabled=False):
    return {"name": name, "kind": kind, "internal": internal, "disabled": disabled}


def _column_sort_key(column):
    # Wildcards first (they explain the most), then ordinary entries, then
    # internal indexes, then names splunkd does not know about.
    order = {"wildcard": 0, "known": 1, "unknown": 3}[column["kind"]]
    if column["kind"] == "known" and column["internal"]:
        order = 2
    return (order, column["name"].lower())


def _imported_sources(role_name, imports, owns):
    """Which roles reached through the role's imports list each entry of an attribute themselves.

    ``owns`` maps each listed role to its own entries of that attribute. Returns
    {entry: [first role listing it, the direct import that role is reached
    through (None when it is a direct import itself), how many roles list it]}.
    Direct imports come first, in the order imported, then the roles further up;
    the entries are in that order too. The page script mirrors this order.
    """
    route = OrderedDict((name, None) for name in imports.get(role_name, []))
    for name, direct in _chain(role_name, imports).items():
        route.setdefault(name, direct)
    found = OrderedDict()
    for name, via in route.items():
        for item in OrderedDict.fromkeys(owns.get(name, [])):
            if item in found:
                found[item][2] += 1
            else:
                found[item] = [name, via, 1]
    return found


def _from_imported(source, held=False):
    """The end of an inherited entry's reason, from what _imported_sources found for it.

    None: splunkd reports the entry but no listed role holds it, so none is named.
    """
    if source is None:
        return "from an imported role"
    name, via, count = source
    text = "from %s %s" % ("role" if held and via is None else "imported role", name)
    if via is not None:
        text += " (through %s)" % via
    if count > 1:
        text += " and %d other%s" % (count - 1, "" if count == 2 else "s")
    return text


def _effective_by_import(explicit, imported, columns, wildcards, sources):
    """Explain why a role reaches columns it does not list explicitly.

    Returns {column name: reason}. The page ticks only explicit entries,
    because those are what a save can change; this map lets it mark the cells
    that are nevertheless effective, so an empty checkbox is not read as "no".
    """
    explicit_set = set(explicit)
    imported_set = set(imported)
    explicit_patterns = [name for name in explicit if is_wildcard(name)] if wildcards else []
    # Which wildcard a reason names: the first in the order of the roles listing them, as the page
    # script has it (splunkd's list is in name order), then any that no listed role holds.
    ordered = [name for name in sources if name in imported_set] + list(imported)
    imported_patterns = [name for name in ordered if is_wildcard(name)] if wildcards else []
    reasons = {}
    for name in columns:
        if name in explicit_set:
            continue
        if name in imported_set:
            reasons[name] = "Inherited " + _from_imported(sources.get(name))
            continue
        if not wildcards or is_wildcard(name):
            # A wildcard column is only "effective" when listed verbatim.
            continue
        match = next((p for p in explicit_patterns if pattern_matches(p, name)), None)
        if match is not None:
            reasons[name] = "Matched by wildcard %s on this role" % match
            continue
        match = next((p for p in imported_patterns if pattern_matches(p, name)), None)
        if match is not None:
            reasons[name] = "Matched by wildcard %s inherited %s" % (match, _from_imported(sources.get(match)))
    return reasons


def _inherited_roles(role_name, imports, held=False):
    """{role: the sentence the pages show} for the roles reached through imports of imports.

    The sentence names a reached role whose own import list has the role. ``held``: ``imports`` has
    the roles a user holds under ``role_name``, which are not imported ones and not called that.
    """
    sources = _imported_sources(role_name, imports, imports)
    return dict((name, "Inherited " + _from_imported(source, held))
                for name, source in sources.items() if name != role_name)


def _chain(role_name, imports):
    """Roles reached through imported roles of imported roles.

    Returns {role: the directly imported role it comes through}, in the order
    the walk reaches them. splunkd reports only the direct list in
    imported_roles, so the chain is walked here. Guards against cycles,
    which splunkd should refuse but which would otherwise loop forever.
    """
    reasons = {}
    for direct in imports.get(role_name, []):
        stack = list(imports.get(direct, []))
        seen = {role_name, direct}
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            reasons.setdefault(current, direct)
            stack.extend(imports.get(current, []))
    return reasons


def _matrix_tab(tab, roles, known_columns):
    """Build one matrix tab: its columns and every role's cells."""
    columns = OrderedDict()
    for column in known_columns:
        columns.setdefault(column["name"], column)

    field_names = [name for name, _label in tab["fields"]]
    for role in roles:
        content = role["content"]
        for field in field_names:
            for item in as_list(content.get(field)) + as_list(content.get("imported_" + field)):
                if item not in columns:
                    kind = "wildcard" if tab["wildcards"] and is_wildcard(item) else "unknown"
                    internal = tab["columns"] == "indexes" and item.startswith("_")
                    columns[item] = _column(item, kind, internal=internal)

    ordered = sorted(columns.values(), key=_column_sort_key)
    column_names = [column["name"] for column in ordered]

    imports = dict((role["name"], as_list(role["content"].get("imported_roles"))) for role in roles)
    # attribute -> role -> its own entries, to name the role an inherited entry comes from.
    owns = dict((field, dict((role["name"], as_list(role["content"].get(field))) for role in roles))
                for field in field_names)
    cells = OrderedDict()
    for role in roles:
        content = role["content"]
        per_field = OrderedDict()
        for field in field_names:
            explicit = as_list(content.get(field))
            if field == "imported_roles":
                # splunkd has no imported_imported_roles; derive the chain.
                effective = dict((name, reason) for name, reason
                                 in _inherited_roles(role["name"], imports).items()
                                 if name not in explicit)
            else:
                effective = _effective_by_import(
                    explicit, as_list(content.get("imported_" + field)),
                    column_names, tab["wildcards"],
                    _imported_sources(role["name"], imports, owns[field]))
            per_field[field] = {"explicit": explicit, "effective": effective}
        cells[role["name"]] = per_field

    return {
        "id": tab["id"],
        "label": tab["label"],
        "type": "matrix",
        "fields": [{"name": name, "label": label} for name, label in tab["fields"]],
        "columns": ordered,
        "cells": cells,
    }


DEFAULT_APP_FIELD = "defaultApp"

# A role's default app is the default_namespace of the stanza [role_<name>] in user-prefs.conf of
# the app user-prefs (observed on 10.6.1), whose objects only some roles can write.
_USER_PREFS_APP = "user-prefs"
_USER_PREFS_STANZA = "role_"


def _acl_writers(acl):
    """The role names splunkd's acl lists as able to write, without "*" and cut to a short line."""
    perms = acl.get("perms") if isinstance(acl, dict) else None
    writers = as_list(perms.get("write")) if isinstance(perms, dict) else []
    text = ", ".join(name for name in writers if name != "*")
    # A hand-made acl could list many roles; the page needs a hint, not the list.
    return text[:_REFUSAL_VALUE_CHARS] + "..." if len(text) > _REFUSAL_VALUE_CHARS else text


def default_app_lock_text(acl):
    """Why a role's default app cannot be changed, from the acl of its user-prefs object.

    The roles come from splunkd, so the text reads right wherever the permission lies (Splunk
    Cloud was not observed). Without a role name (an empty list, or "*") the parenthesis is left out.
    """
    writers = _acl_writers(acl)
    return "Only roles that can write user preferences%s can change a role's default app." % (
        " (%s)" % writers if writers else "")


def default_app_locks(prefs_entries, role_names):
    """``{role: reason}`` for each role in ``role_names`` whose default app the caller cannot write.

    ``prefs_entries`` are ``list_role_prefs`` entries. Only a user-prefs stanza ``role_<name>``
    whose ``acl.can_write`` is exactly False locks its role: a role with no stanza has no object
    to refuse, and anything unexpected leaves the field editable (a refused save explains itself).
    splunkd's own can_write is used because it is true for an account that holds admin_all_objects
    or imports a writer role, which comparing role names would lock out (observed).
    """
    wanted = set(role_names)
    locks = {}
    for entry in prefs_entries or []:
        name = entry.get("name") if isinstance(entry, dict) else None
        acl = entry.get("acl") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name.startswith(_USER_PREFS_STANZA) \
                or not isinstance(acl, dict) or acl.get("app") != _USER_PREFS_APP:
            continue
        role = name[len(_USER_PREFS_STANZA):]
        if role in wanted and acl.get("can_write") is False:
            locks[role] = default_app_lock_text(acl)
    return locks


def _settings_tab(tab, roles, locks=None):
    """Build one settings tab: every role's current and imported values."""
    values = OrderedDict()
    for role in roles:
        content = role["content"]
        per_field = OrderedDict()
        for field, _label, kind in tab["fields"]:
            if kind == "list":
                value = as_list(content.get(field))
                imported = as_list(content.get("imported_" + field))
            else:
                value = as_text(content.get(field))
                imported = as_text(content.get("imported_" + field)) if (
                    "imported_" + field) in content else None
            per_field[field] = {"value": value, "imported": imported}
            if kind == "app" and role["name"] in (locks or {}):
                per_field[field]["locked"] = locks[role["name"]]
        values[role["name"]] = per_field
    fields = []
    for name, label, kind in tab["fields"]:
        record = {"name": name, "label": label, "kind": kind}
        if kind == "int":
            # From the model, so the page cannot drift from what the endpoint accepts.
            record["minimum"], record["maximum"] = whole_number_range(name)
        fields.append(record)
    return {
        "id": tab["id"],
        "label": tab["label"],
        "type": "settings",
        # Optional: how to read the tab's values, shown in its legend.
        "note": tab.get("note"),
        "fields": fields,
        "values": values,
    }


def role_holders(user_entries, role_names):
    """How many users hold each role directly, and the first names (sorted, ignoring case).

    Only roles a user lists themselves count, not roles reached through imported_roles. Every
    name in ``role_names`` is in the result, 0 included; roles that are not in it are ignored.
    ``sole`` counts the users whose only role is this one, and ``sole_names`` is the first of
    them: Splunk deletes a user whose last role is deleted (observed on 10.6.1), so a deletion
    is refused for them.
    """
    wanted = set(role_names)
    holders = dict((name, set()) for name in wanted)
    sole = dict((name, set()) for name in wanted)
    for entry in user_entries or []:
        name = entry.get("name")
        if not name:
            continue
        roles = set(as_list((entry.get("content") or {}).get("roles")))
        for role in roles:
            if role in holders:
                holders[role].add(name)
                if len(roles) == 1:
                    sole[role].add(name)
    result = {}
    for role, names in holders.items():
        ordered = _sorted_names(names)
        only = _sorted_names(sole[role])
        result[role] = {"count": len(ordered), "names": ordered[:MAX_HOLDER_NAMES],
                        "sole": len(only), "sole_names": only[:MAX_HOLDER_NAMES]}
    return result


def _sorted_names(names):
    return sorted(names, key=lambda item: (item.lower(), item))


def default_role_names(texts):
    """The names of the roles that a default ``authorize.conf`` defines.

    ``texts`` is the text of each default authorize.conf (a list, or a dict whose values are the
    texts). A ``[role_<name>]`` stanza makes ``<name>`` a built-in role: splunkd reports the
    same ``removable: false`` for every role, so the files are the only way to tell a built-in
    role from a local one (observed on 10.6.1).
    """
    # Imported here: easyadmin_conf_core imports this module at load.
    import easyadmin_conf_core as conf_core

    names = set()
    for text in (texts.values() if isinstance(texts, dict) else texts):
        for stanza, _attrs in conf_core.parse_conf(text):
            if stanza.startswith("role_") and len(stanza) > len("role_"):
                names.add(stanza[len("role_"):])
    return names


class Refusal(object):
    """Why a role may not be deleted here: a ``kind``, the ``text`` the page shows, and a ``log``
    form that holds no user name."""

    def __init__(self, kind, text, log=None):
        self.kind = kind
        self.text = text
        self.log = log or text


def _own_roles(context, imports):
    """{role the caller holds or reaches through imports: the role they hold that reaches it}."""
    held = sorted(set(as_list((context or {}).get("roles"))))
    reached = {}
    for role in held:
        reached.setdefault(role, role)
    for role in held:
        # _inherited_roles gives only the roles behind the direct imports, so those are added
        # here. The walk stops at a role it has seen, so an import cycle cannot loop.
        stack = list(imports.get(role, []))
        while stack:
            current = stack.pop()
            if current in reached:
                continue
            reached[current] = role
            stack.extend(imports.get(current, []))
    return reached


def delete_refusal(name, role_contents, context, holders, defaults):
    """Whether ``name`` may be deleted here: None when it may, else a ``Refusal``.

    One function for the page's model and the save's re-check, so they cannot differ.
    ``role_contents`` is {role: content} of every role, ``context`` the caller's current-context,
    ``holders`` is ``role_holders`` output or None when the users could not be listed, and
    ``defaults`` the set of built-in role names or None when the default files could not be read
    (fail closed: a built-in role must never look deletable).
    """
    if defaults is None:
        return Refusal("defaults", "Easy Admin could not read Splunk's default authorize.conf, so it "
                                   "cannot tell built-in roles from your own.")
    if name in defaults:
        return Refusal("builtin", "%s is a built-in role, which cannot be deleted here." % name)
    capabilities = as_list((context or {}).get("capabilities"))
    if not any(cap in EDIT_CAPABILITIES for cap in capabilities):
        return Refusal("noedit", "Your account cannot delete roles: it needs the edit_roles or "
                                 "edit_roles_grantable capability.")
    imports = dict((role, as_list(content.get("imported_roles")))
                   for role, content in role_contents.items())
    own = _own_roles(context, imports)
    if name in own:
        if own[name] == name:
            return Refusal("self", "You hold %s yourself. Deleting it could lock you out." % name)
        return Refusal("self", "You hold %s through %s. Deleting it could lock you out."
                       % (name, own[name]))
    if holders is None:
        return Refusal("users", "Deleting a role needs the edit_user capability, so the page can "
                                "check that no user is left without a role.")
    sole = (holders.get(name) or {}).get("sole", 0)
    if sole:
        names = (holders.get(name) or {}).get("sole_names", [])[:MAX_REFUSAL_NAMES]
        listed = ", ".join(names) + (", and %d more" % (sole - len(names)) if sole > len(names) else "")
        who = "1 user holds" if sole == 1 else "%d users hold" % sole
        return Refusal(
            "sole", "%s only %s (%s). Splunk deletes a user whose last role is deleted, and "
                    "creating the role again does not bring them back. Give them another role on "
                    "User management first." % (who, name, listed),
            log="%d user(s) hold only this role" % sole)
    if "edit_roles" not in capabilities:
        # edit_roles_grantable alone: limited to grantable_roles. splunkd was observed to delete
        # a role outside that list, so the app is stricter than splunkd here.
        grantable = set()
        for role in own:
            grantable.update(as_list(role_contents.get(role, {}).get("grantable_roles")))
        if name not in grantable:
            return Refusal("grantable", "%s is not one of the roles you may grant." % name)
    return None


def _delete_state(name, role_contents, context, holders, defaults):
    """A role's ``delete`` field: None (no Delete button) or {"allowed", "reason"}."""
    refusal = delete_refusal(name, role_contents, context, holders, defaults)
    if refusal is None:
        return {"allowed": True, "reason": None}
    if refusal.kind == "builtin":
        return None
    return {"allowed": False, "reason": refusal.text}


def build_model(role_entries, index_entries, capability_names, context,
                holders=None, holders_note=None, defaults=None, app_names=(), apps_note=None,
                default_app_locks=None):
    """Shape roles, indexes and capabilities into the payload the page renders.

    ``holders`` is ``role_holders`` output, or None when the caller's account cannot list users.
    ``defaults`` is the set of built-in role names, or None when the default files could not be
    read (every role then carries the fail-closed reason). ``app_names`` are the apps the caller
    can see, offered as the choice for a default app; ``apps_note`` says why they could not be
    listed (the page then offers each role's saved value only, and does not call it not found).
    ``default_app_locks`` is ``{role: reason}`` for the roles whose default app the caller cannot
    change (see the module's ``default_app_locks``), or None when none is known.
    """
    roles = []
    for entry in role_entries:
        if entry.get("name"):
            roles.append({"name": entry["name"], "content": entry.get("content") or {}})
    roles.sort(key=lambda role: role["name"].lower())

    index_columns = []
    for entry in index_entries:
        name = entry.get("name")
        if not name:
            continue
        content = entry.get("content") or {}
        index_columns.append(_column(
            name, "known",
            internal=name.startswith("_") or _is_true(content.get("isInternal")),
            disabled=_is_true(content.get("disabled"))))

    known = {
        "indexes": index_columns,
        "capabilities": [_column(name, "known") for name in as_list(capability_names)],
        "roles": [_column(role["name"], "known") for role in roles],
    }

    tabs = [_matrix_tab(tab, roles, known[tab["columns"]]) for tab in MATRIX_TABS]
    tabs.extend(_settings_tab(tab, roles, default_app_locks) for tab in SETTINGS_TABS)

    context = context or {}
    can_edit = any(cap in EDIT_CAPABILITIES for cap in as_list(context.get("capabilities")))
    contents = dict((role["name"], role["content"]) for role in roles)
    return {
        "can_edit": can_edit,
        # From here, so the page's wording about what a clone copies cannot drift from the server.
        "clone_copies": list(CLONE_COPIES),
        "user_roles": as_list(context.get("roles")),
        "roles": [{"name": role["name"],
                   "imported_roles": as_list(role["content"].get("imported_roles")),
                   # None = not shown (the caller cannot list users, or splunkd refused).
                   "users": None if holders is None else holders.get(role["name"]),
                   # None = no Delete button (built-in, or a page that cannot edit).
                   "delete": _delete_state(role["name"], contents, context, holders, defaults)
                   if can_edit else None}
                  for role in roles],
        "apps": sorted(set(name for name in app_names if name), key=lambda n: (n.lower(), n)),
        "apps_shown": apps_note is None,
        "apps_note": apps_note,
        "users_shown": holders is not None,
        "users_note": holders_note,
        "tabs": tabs,
    }


def read_model(gateway):
    role_entries = gateway.list_roles()
    index_entries = gateway.list_indexes()
    capability_names = gateway.list_capabilities()
    context = gateway.current_context()

    holders, note = None, None
    if LIST_USERS_CAPABILITY in as_list((context or {}).get("capabilities")):
        try:
            users = gateway.list_users()
        except GatewayError as error:
            # The page is useful without the counts, so it loads and says why. The text is
            # splunkd's own reason; no user name is in it or in the log line.
            logger.warning("Role management: users not listed for counts: %s", error)
            note = ("User counts are not shown: Splunk did not list the users (%s)."
                    % str(error).rstrip(". "))
        else:
            holders = role_holders(users, [entry["name"] for entry in role_entries
                                           if entry.get("name")])
    defaults = None
    if any(cap in EDIT_CAPABILITIES for cap in as_list((context or {}).get("capabilities"))):
        try:
            defaults = gateway.default_role_names()
        except Exception as error:  # pylint: disable=broad-except
            # Fail closed: without the list no role may look deletable. The page still loads.
            logger.warning("Role management: default authorize.conf not read: %s", error)
    locks = None
    if any(cap in EDIT_CAPABILITIES for cap in as_list((context or {}).get("capabilities"))):
        try:
            locks = default_app_locks(gateway.list_role_prefs(),
                                      [entry["name"] for entry in role_entries if entry.get("name")])
        except GatewayError as error:
            # Left editable and silent: a refused save explains itself, and locking on a guess
            # could shut out an account that may write it.
            logger.warning("Role management: user preferences not listed for default apps: %s", error)
    apps_note = None
    try:
        app_names = [entry["name"] for entry in gateway.list_apps()]
    except GatewayError as error:
        # The page is useful without the choice: each saved default app still shows, and the
        # page says why there is nothing else to pick (without the note every saved value would
        # read as not found). A save that changes a default app lists the apps itself and is
        # refused if it cannot, so nothing unchecked is written.
        logger.warning("Role management: apps not listed for the Default app choice: %s", error)
        app_names = []
        apps_note = ("Default app offers only each role's saved value: Splunk did not list the "
                     "apps (%s). Reload the page to choose another." % str(error).rstrip(". "))
    return build_model(role_entries, index_entries, capability_names, context,
                       holders=holders, holders_note=note, defaults=defaults,
                       app_names=app_names, apps_note=apps_note, default_app_locks=locks)


# ------------------------------------------------------------------ changes

def _clean_string(value, what, position, allow_empty=False, of=""):
    if not isinstance(value, str):
        raise EasyAdminError("Change %d: %s must be a string." % (position, what))
    if value != value.strip() or (not value and not allow_empty):
        raise EasyAdminError("Change %d: %s must be non-empty, without surrounding spaces."
                             % (position, what))
    if len(value) > MAX_VALUE_LENGTH:
        raise EasyAdminError("Change %d: %s is longer than %d characters."
                             % (position, what, MAX_VALUE_LENGTH))
    refuse_unencodable(value, "Change %d: %s%s" % (position, what, of))
    return value


def _clean_setting(value, kind, field, position, of=""):
    """Validate a settings value against its kind; returns the value to write."""
    if kind == "list":
        if not isinstance(value, list):
            raise EasyAdminError("Change %d: %s takes a list of values." % (position, field))
        # Counted on the raw list, before any value is cleaned, so the cap
        # bounds the work whatever the values are.
        if len(value) > MAX_LIST_VALUES:
            raise EasyAdminError("Change %d: %s has %d values; at most %d are accepted."
                                 % (position, field, len(value), MAX_LIST_VALUES))
        cleaned = []
        seen = set()
        for item in value:
            item = _clean_string(item, field + " value", position, of=of)
            if item not in seen:
                seen.add(item)
                cleaned.append(item)
        return cleaned
    text = _clean_string(value, field, position, allow_empty=(kind in ("text", "app")), of=of)
    if kind == "int" and not INT_RE.match(text):
        raise EasyAdminError("Change %d: %s must be a whole number." % (position, field))
    if kind == "int":
        # The sign is read from the text: int("-0") is 0, yet splunkd refuses "-0".
        # Neither message carries the value, which can be 4,096 characters.
        minimum, maximum = whole_number_range(field)
        if text.startswith("-") and minimum == 0:
            raise EasyAdminError("Change %d: %s must be 0 or more." % (position, field))
        # int() on at most MAX_VALUE_LENGTH digits is far under Python's digit limit.
        number = int(text)
        if number > maximum:
            raise EasyAdminError("Change %d: %s must be at most %d." % (position, field, maximum))
        if number < minimum:
            raise EasyAdminError("Change %d: %s must be at least %d." % (position, field, minimum))
    return text


def _check_role_in_path(name, what):
    """Refuse a role name that would not stay one segment of a splunkd path, or that would split
    a log line. quote(safe="") encodes "/", but leaves a bare "." or ".." as is, which would make
    it a relative segment of /services/authorization/roles/<name>, and text that is not encodable
    cannot be a segment at all (see path_part). The users and apps pages refuse the same."""
    if (name in (".", "..") or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or not is_encodable(name)):
        raise EasyAdminError("%s %r is not a role name." % (what, name))


def parse_new_roles(raw):
    """Validate the roles to create: ``[{"name", "clone_of"}]`` (``clone_of`` a role or null).

    Returns the same shape, cleaned. Raises EasyAdminError (400) on anything malformed, so a bad
    payload creates nothing. ``clone_of`` may not name another new role of the same request:
    a clone copies a role that exists.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise EasyAdminError("'new_roles' must be a list.")
    if len(raw) > MAX_NEW_ROLES:
        raise EasyAdminError("Too many new roles in one save (%d, at most %d new roles)."
                             % (len(raw), MAX_NEW_ROLES))
    roles = []
    names = set()
    for position, entry in enumerate(raw, 1):
        if not isinstance(entry, dict):
            raise EasyAdminError("New role %d is not an object." % position)
        for field in entry:
            if field not in ("name", "clone_of"):
                raise EasyAdminError("New role %d: %r is not a new role field." % (position, field))
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            raise EasyAdminError("New role %d: name must be a non-empty string." % position)
        if len(name) > MAX_ROLE_NAME:
            raise EasyAdminError("New role %d: a role name can be at most %d characters."
                                 % (position, MAX_ROLE_NAME))
        if name != name.lower():
            raise EasyAdminError("New role %d: use lower case; Splunk saves role names in lower case."
                                 % position)
        if not ROLE_NAME_RE.match(name):
            raise EasyAdminError("New role %d: use lower-case letters, digits, \"_\", \"-\" and \".\", "
                                 "starting with a letter or digit." % position)
        if name in names:
            raise EasyAdminError("New role %d: %s is named twice." % (position, name))
        names.add(name)
        clone_of = entry.get("clone_of")
        if clone_of is not None:
            # Existing role names can hold more than a new one may (Splunk allows spaces and
            # accents), so only what is unsafe to log or send is refused: control characters.
            if (not isinstance(clone_of, str) or not clone_of or clone_of != clone_of.strip()
                    or len(clone_of) > MAX_VALUE_LENGTH
                    or any(ord(char) < 32 or ord(char) == 127 for char in clone_of)):
                raise EasyAdminError("New role %d: clone_of must be the name of a role, without "
                                     "surrounding spaces or control characters, or null." % position)
            _check_role_in_path(clone_of, "New role %d: clone_of" % position)
        roles.append({"name": name, "clone_of": clone_of})
    for position, entry in enumerate(roles, 1):
        if entry["clone_of"] in names:
            raise EasyAdminError("New role %d: clone_of cannot be another new role of this save."
                                 % position)
    return roles


def parse_changes(raw, new_names=(), allow_empty=False, app_names=None):
    """Validate a submitted change list and group it by role.

    Two shapes, by field:

    * matrix field:   ``{"role", "field", "item", "grant": bool}``
    * settings field: ``{"role", "field", "value", "previous"}``, where
      ``previous`` is the value the page showed when it loaded.

    Returns ``OrderedDict(role -> {"matrix": {field -> {"grant": [...],
    "revoke": [...]}}, "settings": {field -> (value, previous)}})`` in
    first-seen order. Raises EasyAdminError on anything malformed, so a bad
    payload changes nothing at all.

    ``new_names`` are the roles this save creates: a change may name one, but only to grant (it
    has nothing to revoke). ``allow_empty`` lets a save of new roles alone carry no changes.

    ``app_names`` is a zero-argument callable returning the names of the apps the caller can see.
    A new default app must be one of them (exact match), or empty: splunkd refuses any other name
    for that role alone, which would lose the role's other changes while other roles are written.
    The callable is called at most once and only when a default app needs checking.
    """
    if not isinstance(raw, list):
        raise EasyAdminError("'changes' must be a list.")
    if not raw and not allow_empty:
        raise EasyAdminError("No changes were submitted.")
    if len(raw) > MAX_CHANGES:
        raise EasyAdminError("Too many changes in one submit (%d, limit %d)."
                             % (len(raw), MAX_CHANGES))

    seen = {}
    plan = OrderedDict()
    known_apps = []  # filled on first use; a list so the loop can test it without a flag
    for position, change in enumerate(raw, 1):
        if not isinstance(change, dict):
            raise EasyAdminError("Change %d is not an object." % position)
        role = _clean_string(change.get("role"), "role", position)
        _check_role_in_path(role, "Change %d: role" % position)
        field = change.get("field")
        per_role = plan.setdefault(role, {"matrix": OrderedDict(), "settings": OrderedDict()})

        if field in MATRIX_FIELDS:
            item = _clean_string(change.get("item"), "item", position,
                                 of=" of %s for role %s" % (field, role))
            grant = change.get("grant")
            if not isinstance(grant, bool):
                raise EasyAdminError("Change %d: grant must be true or false." % position)
            key = (role, field, item)
            if key in seen:
                if seen[key] != grant:
                    raise EasyAdminError("Change %d both grants and revokes %s on role %s."
                                         % (position, item, role))
                continue  # An exact repeat is harmless; apply it once.
            if not grant and role in new_names:
                raise EasyAdminError("Change %d: role %s is new, so there is nothing to revoke."
                                     % (position, role))
            seen[key] = grant
            delta = per_role["matrix"].setdefault(field, {"grant": [], "revoke": []})
            delta["grant" if grant else "revoke"].append(item)
        elif field in SETTING_KINDS:
            kind = SETTING_KINDS[field]
            value = _clean_setting(change.get("value"), kind, field, position, " for role %s" % role)
            previous = change.get("previous")
            if kind == "list":
                previous = as_list(previous) if isinstance(previous, list) else None
            elif not isinstance(previous, str):
                previous = None
            if previous is None:
                raise EasyAdminError("Change %d: previous must be the value the page loaded."
                                     % position)
            for text in previous if kind == "list" else [previous]:
                refuse_unencodable(text, "Change %d: the previous value of %s for role %s"
                                   % (position, field, role))
            if field in per_role["settings"]:
                raise EasyAdminError("Change %d sets %s on role %s twice." % (position, field, role))
            # A value equal to the loaded one writes nothing, so it needs no check (the role may
            # name an app this caller cannot see). A new role has no loaded value: its previous
            # is never compared, so every value it is created with is checked.
            if (kind == "app" and value and app_names is not None
                    and (value != previous or role in new_names)):
                if not known_apps:
                    known_apps.append(set(app_names()))
                if value not in known_apps[0]:
                    # json.dumps keeps a control character or quote from bending the message.
                    raise EasyAdminError(
                        "Change %d: default app %s for role %s is not an app your account can see."
                        % (position, json.dumps(value), role))
            per_role["settings"][field] = (value, previous)
        else:
            # Includes attributes splunkd accepts but Splunk Web's role
            # editor does not offer: the app never does more than the editor.
            raise EasyAdminError("Change %d: %r is not a role attribute this app edits."
                                 % (position, field))

    # A role whose only changes were exact repeats can be left empty: drop it.
    return OrderedDict((role, entry) for role, entry in plan.items()
                       if entry["matrix"] or entry["settings"])


def parse_delete_roles(raw, new_names=(), plan=None):
    """Validate the roles to delete: a list of role names, or None for none. Returns the list.

    Raises EasyAdminError (400) on anything malformed, so a bad payload writes nothing: that
    includes the creates and edits sent with it. A role may not also be created, changed or
    imported by a change of the same save (the deletion would make that change meaningless);
    ``clone_of`` naming a deleted role is allowed, which is how a role is renamed.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise EasyAdminError("'delete_roles' must be a list.")
    if len(raw) > MAX_DELETE_ROLES:
        raise EasyAdminError("Too many roles to delete in one save (%d, at most %d)."
                             % (len(raw), MAX_DELETE_ROLES))
    plan = plan or {}
    imported = set()
    for entry in plan.values():
        imported.update(entry["matrix"].get("imported_roles", {}).get("grant", []))
    names = []
    for position, name in enumerate(raw, 1):
        what = "Role to delete %d" % position
        if not isinstance(name, str) or not name or name != name.strip():
            raise EasyAdminError("%s: the name must be a non-empty string without surrounding "
                                 "spaces." % what)
        if len(name) > MAX_VALUE_LENGTH:
            raise EasyAdminError("%s: the name is longer than %d characters."
                                 % (what, MAX_VALUE_LENGTH))
        _check_role_in_path(name, what)
        if name in names:
            raise EasyAdminError("%s: %s is named twice." % (what, name))
        if name in new_names:
            raise EasyAdminError("%s: %s is also a new role of this save." % (what, name))
        if name in plan:
            raise EasyAdminError("%s: %s is also changed in this save." % (what, name))
        if name in imported:
            raise EasyAdminError("%s: a change of this save makes a role import %s." % (what, name))
        names.append(name)
    return names


def apply_delta(current, grant, revoke):
    """Return ``current`` with ``revoke`` removed and ``grant`` appended.

    Existing order is preserved and duplicates are dropped. (splunkd stores
    these lists sorted anyway, but the request should not depend on that.)
    """
    revoked = set(revoke)
    result = []
    seen = set()
    for name in list(current) + list(grant):
        if name not in revoked and name not in seen:
            seen.add(name)
            result.append(name)
    return result


def _plan_role_update(content, entry):
    """Work out the fields to write for one role, or report stale settings.

    Returns (update, conflicts): ``update`` maps field -> new value for every
    field that actually changes, and ``conflicts`` lists settings changed by
    someone else since the page loaded.
    """
    update = OrderedDict()
    for field, delta in entry["matrix"].items():
        current = as_list(content.get(field))
        wanted = apply_delta(current, delta["grant"], delta["revoke"])
        if set(wanted) != set(current):
            update[field] = wanted

    conflicts = []
    for field, (value, previous) in entry["settings"].items():
        if SETTING_KINDS[field] == "list":
            current = as_list(content.get(field))
            if set(current) != set(previous):
                conflicts.append(field)
            elif set(value) != set(current):
                update[field] = value
        else:
            current = as_text(content.get(field))
            if current != previous:
                conflicts.append(field)
            elif value != current:
                update[field] = value
    return update, conflicts


def _clone_fields(source):
    """What a clone takes from its source role besides the page's own fields (CLONE_COPIES).

    A list is copied when it has values, anything else when it is set. Booleans go as "1"/"0".
    """
    fields = OrderedDict()
    for name in CLONE_COPIES:
        value = source.get(name)
        if isinstance(value, (list, tuple)):
            values = as_list(value)
            if values:
                fields[name] = values
        else:
            text = as_text(value)
            if text != "":
                fields[name] = text
    return fields


def _staged_matrix(plan, name, new_names, blocked=()):
    """A new role's staged grants per field, with imports of roles in ``new_names`` left out.

    Those are added once every new role exists. Returns (now, later): ``now`` is what the create
    sends, ``later`` the imports to add afterwards. ``blocked`` items are dropped from both.
    """
    now = OrderedDict()
    later = []
    entry = plan.get(name)
    if entry is None:
        return now, later
    for field, delta in entry["matrix"].items():
        items = [item for item in delta["grant"] if item not in blocked]
        if field == "imported_roles":
            later = [item for item in items if item in new_names]
            items = [item for item in items if item not in new_names]
        if items:
            now[field] = items
    return now, later


def _staged_settings(plan, name):
    """A new role's staged settings for the create, without its default app.

    A default app is written afterwards: a create that carried one was refused with HTTP 403 for an
    account that cannot write user preferences, and still made the role (observed on 10.6.1).
    """
    entry = plan.get(name)
    return OrderedDict((field, value) for field, (value, _previous) in entry["settings"].items()
                       if field != DEFAULT_APP_FIELD) if entry else OrderedDict()


def _staged_default_app(plan, name):
    """The default app staged for a new role, or "" when none is (an empty one changes nothing)."""
    entry = plan.get(name)
    return entry["settings"][DEFAULT_APP_FIELD][0] if entry and DEFAULT_APP_FIELD in entry["settings"] else ""


def default_app_refusal(gateway, role, error, saved_other):
    """Why a default app was not written, as a clause that follows "Not saved: " or similar.

    A 403 is looked into: when the role's user-prefs object says the caller cannot write it, the
    reason is the page's own words; when that cannot be read, splunkd's text is kept and the
    reason named. Any other error is passed on as it is. ``saved_other`` picks "it" or "the
    default app" for the sentence: the first when the role's other changes were saved too.
    """
    if error.status != 403:
        return str(error)
    acl = None
    try:
        acl = gateway.role_prefs_acl(role)
    except GatewayError as again:
        logger.warning("role=%s default app acl not read: %s", role, again)
    if isinstance(acl, dict) and acl.get("can_write") is False:
        text = default_app_lock_text(acl)
        return text[:1].lower() + text[1:]
    return ("Splunk refused %s for your account (%s). A role's default app is kept in user "
            "preferences, which only some roles can write."
            % ("it" if saved_other else "the default app", plain_refusal(error)))


def _write_default_app(gateway, role, value, saved_other):
    """Write a role's default app on its own. Returns (None, None), or (reason, GatewayError).

    On its own and last because splunkd was observed to write a request's other attributes and
    then answer 403 for the default app, so the page reported saved changes as failed.
    """
    try:
        gateway.update_role(role, OrderedDict([(DEFAULT_APP_FIELD, value)]))
    except GatewayError as error:
        return default_app_refusal(gateway, role, error, saved_other), error
    return None, None


# A copied value longer than this is cut in the refusal message: a deny list can be long, and the
# person can read the whole of it on the source role.
_REFUSAL_VALUE_CHARS = 80


def clone_refusal_message(source_name, copied, error_text):
    """What to say when splunkd refuses the create of a clone with HTTP 403.

    The generic "Client is not authorized" does not say which copied hidden attribute (for example
    srchIndexesDisallowed=_audit) a grant-only user may not set (observed on 10.6.1). The clone must
    not be sent again without them, since it would be more permissive than its source, so the
    message names them, says what to do instead and keeps splunkd's own words at the end.
    """
    # Split by what the value is: one that differs from a new role's default may be why Splunk
    # refused; one that equals it cannot be. When all are defaults, list them all as the
    # attributes, so the sentence never names an empty set.
    own, defaults = [], []
    for name, value in copied.items():
        text = ",".join(value) if isinstance(value, (list, tuple)) else str(value)
        is_default = NEW_ROLE_DEFAULTS.get(name) == as_text(value)
        if len(text) > _REFUSAL_VALUE_CHARS:
            text = text[:_REFUSAL_VALUE_CHARS] + "..."
        (defaults if is_default else own).append("%s=%s" % (name, text))
    if not own:
        own, defaults = defaults, []
    also = (" It also copies these, which every new role already has: %s." % "; ".join(defaults)
            if defaults else "")
    # Quoted (UX W4): a role named "user" or "power" must read as a name inside the sentence.
    return ("Splunk refused to create the clone of \"%s\". The clone copies these hidden attributes "
            "from it: %s.%s Splunk refused the combination for your account, and the role is not created "
            "without them because it would be more permissive than \"%s\". Ask someone with edit_roles "
            "to make the clone, or create a new role and grant what you can. Splunk said: %s"
            % (source_name, "; ".join(own), also, source_name, error_text))


def _create_new_roles(gateway, new_roles, plan, new_names, user, results):
    """Step 1: create each new role with one POST. Returns (created, failed_names).

    ``created`` maps a name to ``{"clone": bool, "later": [...]}`` for the finish step.
    """
    created = OrderedDict()
    failed = set()
    for entry in new_roles:
        name, source_name = entry["name"], entry["clone_of"]
        try:
            fields = OrderedDict()
            copied = OrderedDict()
            if source_name is not None:
                try:
                    copied = _clone_fields(gateway.get_role(source_name))
                    fields.update(copied)
                except GatewayError as error:
                    if error.status != 404:
                        raise
                    raise GatewayError("the role it copies, %s, was not found." % source_name,
                                       status=404)
            now, later = _staged_matrix(plan, name, new_names)
            fields.update(now)
            fields.update(_staged_settings(plan, name))
            try:
                gateway.create_role(name, fields)
            except GatewayError as error:
                # Only the create: a 403 while reading the source cannot be about copied attributes.
                if error.status == 403 and copied:
                    raise GatewayError(clone_refusal_message(source_name, copied, str(error)),
                                       status=403)
                raise
        except GatewayError as error:
            logger.warning("user=%s role=%s create refused: status=%s %s",
                           user, name, error.status, error)
            failed.add(name)
            results.append({"role": name, "status": "error", "message": "Not created: %s" % error})
            continue
        logger.info("user=%s role=%s created%s %s", user, name,
                    " (clone of %s)" % source_name if source_name is not None else "",
                    json.dumps(fields, sort_keys=True))
        created[name] = {"clone": source_name is not None, "later": later}
    return created, failed


def _cut(value):
    """An outside value for a message or a log line: at most ``_REFUSAL_VALUE_CHARS`` long."""
    return value[:_REFUSAL_VALUE_CHARS] + "..." if len(value) > _REFUSAL_VALUE_CHARS else value


def _leftover_text(role, value):
    """The default app a new role was given from an earlier role's user preferences, as words.

    One text for every message about it, so they cannot drift. ``value`` is cut: it comes from a
    conf file. It is quoted, and the response carries it JSON-encoded like every message.
    """
    return ('the default app "%s", which Splunk\'s user preferences kept from an earlier role named "%s"'
            % (_cut(value), role))


# Said when a clone was created but making it exact failed: splunkd's defaults may still be on it.
_FINISH_NOTE = (" The new role may hold the five capabilities Splunk gives every new role "
                "(edit_own_objects, list_all_objects, run_collect, run_mcollect, schedule_rtsearch): "
                "check it on Settings > Roles.")


def _finish_new_role(gateway, name, info, plan, failed_new, user="unknown"):
    """Step 2: make a created role match what was staged. Returns the result for it.

    A clone's matrix lists are set to exactly its staged grants, which removes the five
    capabilities splunkd adds to every new role when the source does not hold them (a clone must
    not be more permissive than its source). A plain new role keeps splunkd's defaults and only
    gains what is still to add. Imports of roles that could not be created are dropped and said.
    The staged default app is written last, on its own (see ``_write_default_app``).

    The role is read back first. A default app it already has, when none was staged, is the one
    splunkd gives a role created again under the name of a deleted role, from the user preferences
    that role left behind (observed on 10.6.1). It is cleared with an empty write of its own, and a
    refusal (an account that cannot write user preferences) is reported with the role left created.
    After a failed finish it is named but not cleared, as a staged default app is not attempted.
    """
    skipped = [item for item in info["later"] if item in failed_new]
    leftover = ""
    try:
        content = gateway.get_role(name)
        leftover = as_text(content.get(DEFAULT_APP_FIELD)) if not _staged_default_app(plan, name) else ""
        staged = _staged_matrix(plan, name, set(info["later"]) | set(failed_new))[0]
        update = OrderedDict()
        matrix = plan.get(name, {"matrix": {}})["matrix"]
        fields = list(MATRIX_FIELDS) if info["clone"] else list(matrix)
        for field in fields:
            current = as_list(content.get(field))
            wanted = list(staged.get(field, []))
            if field == "imported_roles":
                wanted += [item for item in info["later"] if item not in failed_new]
            if not info["clone"]:
                wanted = apply_delta(current, wanted, [])
            if set(wanted) != set(current):
                update[field] = wanted
        if update:
            gateway.update_role(name, update)
    except GatewayError as error:
        message = "Created, but not everything was saved: %s%s" % (error, _FINISH_NOTE
                                                                  if info["clone"] else "")
        if leftover:
            message += " It also starts with %s; it was not cleared." % _leftover_text(name, leftover)
        return {"role": name, "status": "error", "created": True, "message": message}
    app = _staged_default_app(plan, name)
    refused = None
    clearing = bool(leftover) and not app   # a refusal is then about clearing, not about a staged one
    if app:
        refused = _write_default_app(gateway, name, app, True)[0]
    elif leftover:
        refused = _write_default_app(gateway, name, "", False)[0]
        if refused is None:
            # json.dumps: the value comes from a conf file and must not break or forge a line.
            logger.info("user=%s role=%s updated %s (default app %s kept in user preferences from "
                        "an earlier role of this name, cleared)", user, name,
                        json.dumps({DEFAULT_APP_FIELD: ""}), json.dumps(_cut(leftover)))
    if refused is not None:
        # A refused clear names the default app the role keeps: the log is the only lasting record
        # that the role starts with an earlier role's app, and no default app was asked for.
        logger.warning("user=%s role=%s default app not saved: %s%s", user, name, refused,
                       " (default app %s kept in user preferences from an earlier role of this name, "
                       "not cleared)" % json.dumps(_cut(leftover)) if clearing else "")
    if skipped:
        message = ("Created, but not everything was saved: it would import %s, "
                   "which could not be created." % ", ".join(skipped))
        if refused is not None and clearing:
            message += (" It also starts with %s, and it could not be cleared: %s"
                        % (_leftover_text(name, leftover), refused))
        elif refused is not None:
            message += " Its default app was not saved either: %s" % refused
        return {"role": name, "status": "error", "created": True, "message": message}
    if refused is not None and clearing:
        return {"role": name, "status": "error", "created": True,
                "message": "Created, but it starts with %s, and it could not be cleared: %s"
                           % (_leftover_text(name, leftover), refused)}
    if refused is not None:
        return {"role": name, "status": "error", "created": True,
                "message": "Created, but its default app was not saved: %s" % refused}
    return {"role": name, "status": "created", "message": ""}


def _fresh_holders(gateway, context, role_names):
    """``role_holders`` from a fresh user list, or None when the caller may not list users or
    splunkd refused the list (the deletion is then refused: a user could be left with no role)."""
    if LIST_USERS_CAPABILITY not in as_list((context or {}).get("capabilities")):
        return None
    try:
        return role_holders(gateway.list_users(), role_names)
    except GatewayError as error:
        logger.warning("Delete role: users not listed: %s", error)
        return None


# splunkd's own words are cut to this in a message and a log line: outside text of unknown size.
_SPLUNK_SAID_CHARS = 300


def _said_by_splunk(error):
    """A refusal's text on one line, without the management URL, and short."""
    text = " ".join(plain_refusal(error).split())
    return text[:_SPLUNK_SAID_CHARS] + "..." if len(text) > _SPLUNK_SAID_CHARS else text


def _in_brackets(said):
    """Splunk's words as they sit in "(...)": without their own full stop. The "..." that marks a
    cut text stays, or the reason would look complete."""
    return said if said.endswith("...") else said.rstrip(".")


def _remove_default_app(gateway, role):
    """Remove the default app splunkd keeps for a role that has just been deleted.

    splunkd leaves the stanza [role_<name>] in user-prefs behind, and a role created again under
    that name gets the old default app back (observed on 10.6.1; Easy Admin's own create clears
    it again, see ``_finish_new_role``). Only this role's stanza is
    touched: sweeping up others could remove the default app of a role this account cannot see.

    Returns ``(state, message, note)``: ``state`` is "removed", "left" or None (there is no default
    app to speak of), ``message`` explains a "left", and ``note`` ends the audit line. No
    GatewayError leaves here: the role is gone and must be reported as deleted.
    """
    again = 'A new role named "%s" would start with it, so check its default app if you create one.' % role
    try:
        prefs = gateway.role_prefs(role)
    except GatewayError as error:
        said = _said_by_splunk(error)
        return ("left", "Deleted, but Easy Admin could not check whether Splunk still keeps its "
                "default app (%s). If it does, a new role named \"%s\" would start with it, so check "
                "its default app if you create one." % (_in_brackets(said), role),
                " (default app not checked in user preferences: status=%s %s)" % (error.status, said))
    # A read in an app's namespace also answers with objects other apps share into it.
    if prefs is None or prefs["acl"].get("app") != _USER_PREFS_APP:
        return None, "", ""
    value = as_text(prefs["content"].get("default_namespace"))
    reason = note = None
    if prefs["acl"].get("can_write") is False:
        writers = _acl_writers(prefs["acl"])
        reason = "only roles that can write user preferences%s can remove it" % (
            " (%s)" % writers if writers else "")
        note = "no write permission"
    else:
        # Also for a stanza with no default app in it: nothing is left for a later role to find.
        try:
            gateway.delete_role_prefs(role)
        except GatewayError as error:
            if error.status != 404:
                said = _said_by_splunk(error)
                reason = "Splunk did not remove it (%s)" % _in_brackets(said)
                note = "status=%s %s" % (error.status, said)
    if not value:
        return None, "", ""
    if len(value) > _REFUSAL_VALUE_CHARS:
        value = value[:_REFUSAL_VALUE_CHARS] + "..."
    # json.dumps in the log: the value comes from a conf file and must not break or forge a line.
    logged = json.dumps(value)
    if reason is None:
        return "removed", "", " (default app %s removed from user preferences)" % logged
    return ("left", "Deleted, but its default app (\"%s\") is still in Splunk's user preferences: %s. %s"
            % (value, reason, again),
            " (default app %s left in user preferences: %s)" % (logged, note))


def _delete_roles(gateway, names, user, results):
    """Step 4: delete each role, after every check is made again with fresh reads.

    The page's own flags are only for display: a hand-made request gets the same refusals.
    A refused role is never sent to splunkd. splunkd was observed to answer an error to a DELETE
    that still deleted the role (the caller's own last role), so after an error the role is read
    again and a 404 counts as deleted. A deleted role's saved default app is then removed, or the
    result says why it is still there (``default_app``: "removed" or "left").
    """
    if not names:
        return
    try:
        contents = dict((entry["name"], entry["content"]) for entry in gateway.list_roles()
                        if entry.get("name"))
        context = gateway.current_context() or {}
    except GatewayError as error:
        for name in names:
            logger.warning("user=%s role=%s delete refused: status=%s %s",
                           user, name, error.status, error)
            results.append({"role": name, "status": "error", "message": "Not deleted: %s" % error})
        return
    try:
        defaults = gateway.default_role_names()
    except Exception as error:  # pylint: disable=broad-except
        logger.warning("Delete role: default authorize.conf not read: %s", error)
        defaults = None
    holders = _fresh_holders(gateway, context, list(contents))
    deleted_any = False
    for name in names:
        if deleted_any:
            # An earlier deletion of this save may have left a user holding only this role.
            holders = _fresh_holders(gateway, context, list(contents))
            deleted_any = False
        if name not in contents:
            message = "Splunk has no role named %s; it may have been deleted elsewhere." % name
            logger.warning("user=%s role=%s delete refused: no such role", user, name)
            results.append({"role": name, "status": "error", "message": "Not deleted: " + message})
            continue
        refusal = delete_refusal(name, contents, context, holders, defaults)
        if refusal is not None:
            logger.warning("user=%s role=%s delete refused: %s", user, name, refusal.log)
            results.append({"role": name, "status": "error",
                            "message": "Not deleted: %s" % refusal.text})
            continue
        said = ""
        try:
            gateway.delete_role(name)
        except GatewayError as error:
            try:
                gateway.get_role(name)
            except GatewayError as again:
                if again.status != 404:
                    logger.warning("user=%s role=%s delete refused: status=%s %s",
                                   user, name, error.status, error)
                    results.append({"role": name, "status": "error",
                                    "message": "Not deleted: %s" % error})
                    continue
                said = " (splunkd said: %s, but the role is gone)" % error
            else:
                logger.warning("user=%s role=%s delete refused: status=%s %s",
                               user, name, error.status, error)
                results.append({"role": name, "status": "error",
                                "message": "Not deleted: %s" % error})
                continue
        state, message, note = _remove_default_app(gateway, name)
        # One line per role, at INFO: a second line, or a warning, would show in Recent changes as
        # another deletion, or as one that was not applied.
        logger.info("user=%s role=%s deleted%s%s", user, name, said, note)
        result = {"role": name, "status": "deleted", "message": message}
        if state:
            result["default_app"] = state
        results.append(result)
        deleted_any = True


def submit_changes(gateway, raw_changes, user="unknown", raw_new_roles=None, raw_delete_roles=None):
    """Apply a validated save: create the new roles, then change roles, one write per role.

    A changed default app is a second write, made last: splunkd was observed to write a request's
    other attributes and then answer 403 for it, which the page reported as the whole role failing.

    Order: every new role is created (one POST each); each is then finished (matrix lists made
    exact, imports of other new roles added); then the existing roles are changed. A new role can
    therefore be imported by an existing one, or import another new one, in the same save.
    A new role that splunkd gave a default app from a deleted role of the same name, with none
    staged, has it cleared.

    Checkbox changes are deltas: each existing role is re-read just before its write and only the
    submitted items are altered, so an edit made elsewhere since the page loaded is not
    overwritten. A settings change replaces the value, so it is refused for that role if the
    value is no longer what the page loaded; the person reloads and decides again.

    splunkd has no transaction across roles, so this is not atomic. Every role is attempted and
    reported individually; one refusal does not stop the rest. A role that could not be created
    gets none of its staged changes (the name may belong to a role the caller cannot see), and an
    existing role that would import it is not written either. Deletions come last, so a clone
    of a role deleted in the same save has read it first (how a role is renamed). Each deletion
    also removes the default app splunkd keeps for the role (see _remove_default_app).
    """
    new_roles = parse_new_roles(raw_new_roles)
    new_names = set(entry["name"] for entry in new_roles)
    # Every part is validated before anything is written, so a bad one writes nothing. A save of
    # deletions alone carries no changes, so an empty change list is allowed for it too.
    plan = parse_changes(raw_changes, new_names,
                         allow_empty=bool(new_roles or raw_delete_roles),
                         app_names=lambda: [entry["name"] for entry in gateway.list_apps()
                                            if entry["name"]])
    delete_names = parse_delete_roles(raw_delete_roles, new_names, plan)
    results = []

    created, failed_new = _create_new_roles(gateway, new_roles, plan, new_names, user, results)
    finished = dict((name, _finish_new_role(gateway, name, info, plan, failed_new, user))
                    for name, info in created.items())
    # Results follow the request's order of new roles, errors from step 1 included.
    by_name = dict((r["role"], r) for r in results)
    by_name.update(finished)
    results = [by_name[entry["name"]] for entry in new_roles]

    for role, entry in plan.items():
        if role in new_names:
            continue
        blocked = [item for item in entry["matrix"].get("imported_roles", {}).get("grant", [])
                   if item in failed_new]
        if blocked:
            results.append({"role": role, "status": "error", "message":
                            "Not saved: it would import %s, which could not be created."
                            % ", ".join(blocked)})
            continue
        try:
            content = gateway.get_role(role)
            update, conflicts = _plan_role_update(content, entry)
            if conflicts:
                results.append({"role": role, "status": "error", "message":
                                "Changed elsewhere since the page loaded: %s. Reload and try again."
                                % ", ".join(conflicts)})
                continue
            if not update:
                results.append({"role": role, "status": "unchanged",
                                "message": "Role already matched the requested state."})
                continue
            # The default app goes in a request of its own, after the rest (see _write_default_app).
            app_update = update.pop(DEFAULT_APP_FIELD, None)
            if update:
                gateway.update_role(role, update)
        except GatewayError as error:
            logger.warning("user=%s role=%s update refused: status=%s %s",
                           user, role, error.status, error)
            results.append({"role": role, "status": "error", "message": str(error)})
            continue
        refused = None
        if app_update is not None:
            refused, refusal = _write_default_app(gateway, role, app_update, bool(update))
            if refused is None:
                update[DEFAULT_APP_FIELD] = app_update
            else:
                logger.warning("user=%s role=%s default app refused: status=%s %s",
                               user, role, refusal.status, refusal)
        # An audit trail of who changed which role, in the app's own log.
        if update:
            logger.info("user=%s role=%s updated %s", user, role, json.dumps(update, sort_keys=True))
        if refused is None:
            results.append({"role": role, "status": "updated", "message": ""})
        else:
            others = [field for field in update if field != DEFAULT_APP_FIELD]
            results.append({"role": role, "status": "error", "message":
                            ("Saved, except its default app: %s" if others else "Not saved: %s")
                            % refused})

    _delete_roles(gateway, delete_names, user, results)

    return {
        "results": results,
        "created": sum(1 for r in results if r["status"] == "created"),
        "updated": sum(1 for r in results if r["status"] == "updated"),
        "deleted": sum(1 for r in results if r["status"] == "deleted"),
        "unchanged": sum(1 for r in results if r["status"] == "unchanged"),
        "failed": sum(1 for r in results if r["status"] == "error"),
    }


def request_size(body):
    """The size of a POST body in bytes (UTF-8 for text), 0 for no body."""
    if body is None:
        return 0
    if isinstance(body, bytes):
        return len(body)
    return len(body.encode("utf-8", "replace"))


def megabytes(count):
    """A byte count for a message: "16 MB", "17.2 MB"; one decimal unless whole."""
    value = round(count / (1024.0 * 1024.0), 1)
    return ("%d MB" % value) if value == int(value) else ("%.1f MB" % value)


def check_request_size(body, user="unknown", action="save", lead="", advice=None, page="unknown"):
    """Refuse a body over MAX_REQUEST_BYTES before it is parsed (HTTP 413).

    ``action`` is the word the page's button uses ("save" on the role page,
    "Apply" on the app page); the message uses it as written, capitalised at
    the start of a sentence, and the log line lower-cases it. ``lead`` is an
    optional sentence put before the message ("Nothing was exported. ") and
    ``advice`` replaces the closing "<Action> the changes in smaller batches."
    for a request that sends no changes. Pass literals, never text from the
    request: they go into the message and the log line unescaped. Every
    endpoint shares this one check so a fix cannot reach only one of them.

    ``page`` ("roles", "users", "apps") says which endpoint refused. It goes into the log
    line only, as ``page=``, so Recent changes can tell Role management's refused save from
    User management's; a caller that gives none logs ``page=unknown``. It stays out of the
    message because ``action`` is what the person reads there ("This save is ...").
    """
    size = request_size(body)
    if size > MAX_REQUEST_BYTES:
        logger.warning("user=%s action=%s page=%s refused: request is %d bytes, over the %d byte limit",
                       user, action.lower(), page, size, MAX_REQUEST_BYTES)
        if advice is None:
            advice = "%s the changes in smaller batches." % (action[:1].upper() + action[1:])
        raise EasyAdminError(
            "%sThis %s is %s, and one %s can send at most %s. %s"
            % (lead, action, megabytes(size), action, megabytes(MAX_REQUEST_BYTES), advice), status=413)
    return size


def query_dict(pairs):
    """A persistent-handler query (a list of [name, value] pairs) as {name: value}.

    splunkd passes the query string this way; the last value wins and an
    entry that is not a two-item list or tuple is skipped.
    """
    query = {}
    for pair in pairs or []:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            query[pair[0]] = pair[1]
    return query


def extract_request(body):
    """Pull ``(new_roles, changes, delete_roles)`` out of a POST body.

    The page sends JSON (``{"new_roles": [...], "changes": [...]}``). A form-encoded body with
    ``new_roles`` and ``changes`` fields holding those JSON lists is accepted too, because that
    is what generic REST clients (and this repo's live tests) send. ``new_roles`` and
    ``delete_roles`` are None when absent; ``changes`` is [] when absent but roles are being
    created or deleted, else None (refused later).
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
                raise EasyAdminError("Request body is not valid JSON.")
            new_roles = document.get("new_roles")
            changes = document.get("changes")
            delete_roles = document.get("delete_roles")
        else:
            fields = parse_qs(text, keep_blank_values=True)
            if not any(name in fields for name in ("changes", "new_roles", "delete_roles")):
                raise EasyAdminError("Request has no 'changes' field.")
            new_roles = json.loads(fields["new_roles"][0]) if "new_roles" in fields else None
            changes = json.loads(fields["changes"][0]) if "changes" in fields else None
            delete_roles = (json.loads(fields["delete_roles"][0]) if "delete_roles" in fields
                            else None)
    except ValueError:
        raise EasyAdminError("Request body is not valid JSON.")
    if changes is None and (new_roles or delete_roles):
        changes = []
    return new_roles, changes, delete_roles


def extract_changes(body):
    """The change list of a POST body (see extract_request)."""
    return extract_request(body)[1]


# A download is sent as the file itself (see file_response). Names are made by
# the server, so this is a bug check: nothing in it can end a header line. It
# admits every name the exports make: a 100-character app name, "-", a version
# of up to 64 of [0-9A-Za-z._+-] (export_core.VERSION_RE) and ".spl".
FILENAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+\-]{0,179}\Z")

# The summary rides in one response header. 8 KB is the header buffer many
# proxies start from, so a longer list is cut and counted ("and N more").
MAX_SUMMARY_HEADER = 8192
SUMMARY_LISTS = ("excluded", "from_default", "not_exported")


class FileResult(object):
    """A file to download plus the summary the page shows about it."""

    def __init__(self, filename, data, content_type, summary):
        self.filename = filename
        self.data = data
        self.content_type = content_type
        self.summary = summary


def _summary_header(summary):
    """The summary as ASCII JSON of at most MAX_SUMMARY_HEADER bytes (lists cut from the end)."""
    def encode(value):
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))

    sent = dict(summary)
    cut = {}
    text = encode(sent)
    while len(text) > MAX_SUMMARY_HEADER:
        # Halve the longest list until it fits; a count says how many went.
        name = max((n for n in SUMMARY_LISTS if sent.get(n)), key=lambda n: len(encode(sent[n])), default=None)
        if name is None:
            raise EasyAdminError("The export summary is too long to send.", status=500)
        keep = len(sent[name]) // 2
        cut[name] = cut.get(name, 0) + len(sent[name]) - keep
        sent[name] = sent[name][:keep]
        sent[name + "_more"] = cut[name]
        text = encode(sent)
    return text


def file_response(result):
    """(headers, body bytes) that make splunkd send ``result`` as an attachment."""
    if not FILENAME_RE.match(result.filename or ""):
        logger.error("Refused a download name that is not a plain file name")
        raise EasyAdminError("Easy Admin could not name the download.", status=500)
    return ({
        "Content-Type": result.content_type,
        "Content-Disposition": 'attachment; filename="%s"' % result.filename,
        # The files can hold keys and passwords: nothing may keep a copy.
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-EasyAdmin-Export": _summary_header(result.summary),
    }, result.data)


def error_payload(message):
    # Same shape as splunkd's own errors, so clients need one parser.
    return {"messages": [{"type": "ERROR", "text": message}]}


def handle_request(method, body, gateway, user="unknown"):
    """Route one REST call. Returns ``(http_status, json_serialisable_payload)``."""
    method = (method or "").upper()
    try:
        if method == "GET":
            return 200, read_model(gateway)
        if method == "POST":
            check_request_size(body, user=user, page="roles")
            new_roles, changes, delete_roles = extract_request(body)
            return 200, submit_changes(gateway, changes, user=user, raw_new_roles=new_roles,
                                       raw_delete_roles=delete_roles)
        return 405, error_payload("Method %s is not supported." % method)
    except EasyAdminError as error:
        return error.status, error_payload(str(error))
    except GatewayError as error:
        return error.status, error_payload(str(error))
