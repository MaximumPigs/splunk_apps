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

"""Pure logic for Easy Admin user management.

Nothing here imports from Splunk, so all of it is unit tested without a Splunk
install. Everything that talks to splunkd goes through a *gateway* object the
caller supplies (see easyadmin_users_rest.UsersGateway); tests pass a fake one.

A gateway provides:

    list_users()         -> [{"name": str, "content": dict}, ...]
    list_roles()         -> [{"name": str, "content": dict}, ...]
    list_apps()          -> [{"name": str, "content": dict}, ...]
    current_context()    -> {"username": str, "capabilities": [...], "roles": [...]}
    get_user(name)       -> content dict of one user
    update_user(name, {field: [value, ...] or "value"})

and raises GatewayError when splunkd refuses a call.

What splunkd does with each field was observed on 10.6.1 (see the README):

* ``roles`` is replaced as a whole list, and a role name splunkd does not know
  is dropped silently with a 200. So grants are checked against the role list
  here, and the roles are read back after the write.
* ``locked-out=0`` unlocks; ``locked-out=1`` does nothing. Only unlocking is
  offered.
* ``force-change-pass=1`` is accepted but cannot be read back, so the page can
  offer it as an action and cannot show whether one is pending.
* ``tz``, ``email`` and ``realname`` are not validated by splunkd, so the first
  two are checked here. Its one check on them is length: each takes at most
  1023 characters, counted as characters (1023 emoji are stored), and 1024 is
  refused with HTTP 400 "exceeds maximum length of 1024 characters".

* ``last_successful_login`` (a read-only attribute of a user) was observed on 10.6.1.1 as: the key
  absent for a native user who never signed in, ``0`` after only a failed sign-in, and epoch
  seconds (an int in JSON, a string through ``| rest``) after a sign-in, REST ones included. A SAML
  or LDAP user and Splunk 9.3 could not be observed, so nothing is inferred for them.

* ``tz``, ``defaultApp``, ``defaultAppIsUserOverride`` and ``defaultAppSourceRole`` are left out,
  together, of another user's record for an account with ``edit_user`` but not
  ``admin_all_objects``, whatever the user has set; for an administrator an unset ``tz`` is
  there as ``""``. The account's own record has them. Such an account's writes of ``tz`` or
  ``defaultApp`` were refused with HTTP 400 ``Argument "tz" is not supported by this handler.``

Must remain valid on Python 3.9 as well as 3.13: no match statements, no
"X | Y" annotations.
"""

import json
import logging
import re
import time
from collections import OrderedDict

import easyadmin_core as core
from easyadmin_core import (  # noqa: F401  (re-exported: the REST script and tests use them)
    EasyAdminError, GatewayError, MAX_REQUEST_BYTES, MAX_VALUE_LENGTH, as_list, as_text,
    error_payload, extract_changes)

logger = logging.getLogger("easyadmin")

# Holding this lets a user edit users; splunkd also limits which roles and
# users each editor may touch, and the page shows what it returns.
EDIT_CAPABILITY = "edit_user"

# The settings table's columns: (name, label, kind). Only what Splunk Web's
# own user editor and the probe showed as safe to write. Passwords are never
# a field here: no secret is typed into the page.
SETTINGS_FIELDS = (
    ("realname", "Full name", "text"),
    ("email", "Email", "text"),
    ("tz", "Time zone", "text"),
    ("defaultApp", "Default app", "app"),
)
SETTING_KINDS = OrderedDict((name, kind) for name, _label, kind in SETTINGS_FIELDS)
SETTING_LABELS = dict((name, label.lower() if name != "defaultApp" else "default app")
                      for name, label, _kind in SETTINGS_FIELDS)

# The most characters splunkd stores in a text setting (see the module docstring: it refuses
# 1024 although its message names 1024 as the maximum). Checked here so the whole save is refused
# before anything is written, and sent to the page with each field so it can refuse first. Under
# easyadmin_core.MAX_VALUE_LENGTH, which still bounds every string the endpoint reads.
SETTING_MAX_LENGTH = 1023
# Settings splunkd can leave out of another user's record (see the module docstring): the model
# gives them as null, and a change may say it was based on that.
WITHHELD_FIELDS = ("tz", "defaultApp")

ROLE_FIELD = "roles"
ACTIONS = ("unlock", "force_password_change")

# One submit carries the whole page's pending edits; see easyadmin_core.
MAX_CHANGES = core.MAX_CHANGES

# \Z, not $: "$" also matches before a trailing newline, which would let a
# value with a newline through (knowledge/lessons/security-secret-name-match-anchored.md).
TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+)*\Z")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\Z")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

# The same two formats for the page, which checks them as a field is left; _clean_value stays the
# authority. They are JavaScript source: "\Z" is "$" there (the page uses no "m" flag, so "$" is the
# very end), and the email class is written out because JavaScript's "\s" is not Python's (U+FEFF,
# U+0085 and U+001C-1F differ): every character \s or CONTROL_RE refuses here is listed.
_NOT_IN_EMAIL = (r"@\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000")
PAGE_PATTERNS = {
    "tz": TZ_RE.pattern.replace(r"\Z", "$"),
    "email": "^[^%s]+@[^%s]+$" % (_NOT_IN_EMAIL, _NOT_IN_EMAIL),
}


_TIME_ZONES = []  # one cached set per process; available_timezones() scans the disk


def _known_time_zones():
    """Names the host knows, or an empty set when it cannot say.

    Splunk's bundled Python may lack tzdata; the shape check still applies then.
    Cached: the scan took 0.1 s here and a bulk edit checks one name per change.
    """
    if not _TIME_ZONES:
        try:
            import zoneinfo  # noqa: WPS433  (3.9+; absent or empty on some installs)
            _TIME_ZONES.append(frozenset(zoneinfo.available_timezones()))
        except Exception:  # pylint: disable=broad-except
            _TIME_ZONES.append(frozenset())
    return _TIME_ZONES[0]


def read_only_reason(user_type):
    """Why a user cannot be edited here, or None when it can.

    Fails closed: only a native Splunk user is editable. LDAP and SAML users
    get their roles from group mappings, and the exact ``type`` values they
    report were not observable on the dev target (no LDAP or SAML there), so
    anything that is not "Splunk" is read-only.
    """
    text = as_text(user_type).strip()
    if not text or text.lower() == "splunk":
        return None
    return ("Signed in through %s: roles come from its group mappings, so change them there."
            % text)


# ------------------------------------------------------------------ reading

# ------------------------------------------------------- effective access
#
# What a user ends up with across all their roles. Each rule below was observed on Splunk 10.6.1
# with sandbox users who searched, not read from documentation (item 184; the README repeats
# only these):
#
# * srchFilter: every non-empty filter on the user's roles and the roles they import is OR-ed.
#   A role with no filter adds nothing: it does not lift the other roles' filters.
# * srchIndexesAllowed / srchIndexesDefault / capabilities: the union over those roles.
# * srchIndexesDisallowed removes an index even when another role allows it, wildcards too.
# * srchJobsQuota, rtSrchJobsQuota, srchTimeWin, srchTimeEarliest: the highest value; 0 means no
#   limit and wins; -1 (unset) is ignored. Imported roles count. splunkd's own imported_* fields
#   are not used: imported_srchTimeEarliest said -1 for a role whose user was held to 3600.
# * defaultApp is not inherited: the user's own value wins, else the first of the user's own
#   roles, in name order, that sets one, else Splunk's default.
# * srchDiskQuota and the two cumulative quotas could not be observed (a disk quota cannot be
#   hit on the dev box; the cumulative ones are totals shared by every holder), so they are
#   listed per role and never combined.
ACCESS_LISTS = ("srchIndexesAllowed", "srchIndexesDefault", "srchIndexesDisallowed", "capabilities")


def _limit_records():
    labels = dict((name, label) for tab in core.SETTINGS_TABS
                  for name, label, _kind in tab["fields"])
    combined = ("srchJobsQuota", "rtSrchJobsQuota", "srchTimeWin", "srchTimeEarliest")
    per_role = ("srchDiskQuota", "cumulativeSrchJobsQuota", "cumulativeRTSrchJobsQuota")
    # Labels come from Role management's own table so the two pages cannot word them differently.
    return tuple({"name": name, "label": labels[name], "combined": name in combined}
                 for name in combined + per_role)


LIMIT_FIELDS = _limit_records()
COMBINED_LIMITS = tuple(l["name"] for l in LIMIT_FIELDS if l["combined"])
PER_ROLE_LIMITS = tuple(l["name"] for l in LIMIT_FIELDS if not l["combined"])

# What the panel shows when no role sets a default app (observed: splunkd reports launcher,
# source role "system").
SYSTEM_DEFAULT_APP = "launcher"

_WHOLE_NUMBER_RE = re.compile(r"^-?[0-9]{1,15}\Z")


def _whole_number(value):
    """An int, or None when absent or not a whole number.

    splunkd sends numbers in JSON and strings through ``| rest``; a bool is not a number here.
    Bounded so the page's float arithmetic and this module agree.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if abs(value) < 10 ** 15 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and abs(value) < 10 ** 15 else None
    text = str(value).strip()
    return int(text) if _WHOLE_NUMBER_RE.match(text) else None


LAST_LOGIN_FIELD = "last_successful_login"
# 31 Dec 9999: the latest time a JavaScript Date can show, so the page never draws "Invalid Date".
LAST_LOGIN_MAX = 253402300799
DAY_SECONDS = 86400


def last_login(content, native, reported, now):
    """(epoch, status, days) of a user's last successful sign-in.

    status is "signed_in" (a positive epoch), "never" (a native user with the key absent or 0:
    observed on 10.6.1.1) or "not_reported". A user who is not native Splunk (SAML, LDAP) with no
    usable time is "not_reported", never "never": whether Splunk tracks it for them could not be
    observed. So is any malformed value, and every user when no listed user carries the key.
    days counts whole days up to ``now`` (the server's clock) and is 0 for a time in the future.
    """
    raw = content.get(LAST_LOGIN_FIELD)
    epoch = _whole_number(raw)
    if epoch is not None and 0 < epoch <= LAST_LOGIN_MAX:
        return epoch, "signed_in", max(0, (now - epoch) // DAY_SECONDS)
    if reported and native and (raw is None or epoch == 0):
        return None, "never", None
    return None, "not_reported", None


def role_access(content):
    """One role's own access values, as the page merges them.

    Only the role's own values: splunkd's ``imported_*`` fields are not used (see above), the
    page walks the import chain itself.
    """
    access = OrderedDict((name, sorted(set(as_list(content.get(name))))) for name in ACCESS_LISTS)
    access["srchFilter"] = as_text(content.get("srchFilter"))
    access["defaultApp"] = as_text(content.get("defaultApp"))
    for limit in LIMIT_FIELDS:
        access[limit["name"]] = _whole_number(content.get(limit["name"]))
    return access


def _reached_roles(role_names, roles_by_name):
    """``(direct, imported, unknown)``: the roles held, the ones reached through them as
    ``(role, held role it comes through)`` and the names not in ``roles_by_name``.

    The chain is walked here because splunkd reports only the direct imports, and a cycle (which
    splunkd should refuse) must not loop.
    """
    held = sorted(set(role_names))
    direct = [r for r in held if r in roles_by_name]
    unknown = set(r for r in held if r not in roles_by_name)
    seen = set(held)
    imported = {}
    for top in direct:
        stack = list(as_list(roles_by_name[top].get("imported_roles")))
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            if current not in roles_by_name:
                unknown.add(current)
                continue
            imported[current] = top
            stack.extend(as_list(roles_by_name[current].get("imported_roles")))
    return direct, sorted(imported.items()), sorted(unknown)


def _glob_covers(pattern, name):
    """True when an index entry ``pattern`` covers ``name``, wildcard or not."""
    return pattern == name or (not core.is_wildcard(name) and core.pattern_matches(pattern, name))


def _combine_limit(entries, field):
    """``{"value", "source", "no_limit"}`` for one combined limit.

    ``entries`` is ``[(role, via, access)]`` sorted by role. 0 wins as "no limit"; otherwise the
    highest set value; negative (unset, -1) values are ignored.
    """
    values = [(a[field], role, via) for role, via, a in entries
              if a.get(field) is not None and a[field] >= 0]
    if not values:
        return {"value": None, "source": None, "no_limit": False}
    zero = [v for v in values if v[0] == 0]
    # max() keeps the first of equal values, so a tie goes to the role first by name.
    value, role, via = zero[0] if zero else max(values, key=lambda v: v[0])
    return {"value": value, "source": {"role": role, "via": via}, "no_limit": bool(zero)}


def effective_access(role_names, roles_by_name, user_default_app=""):
    """What a user holding ``role_names`` ends up with. The pure twin of ``effectiveAccess`` in
    easyadmin_common.js: same keys, same order, same values (a shared test holds them to it).

    ``roles_by_name`` maps a role name to ``{"imported_roles": [...], "access": role_access(...)}``,
    the entries of the model's ``roles``. A *source* is ``{"role": r, "via": held role or None}``.
    """
    direct, imported, unknown = _reached_roles(as_list(role_names), roles_by_name)
    entries = [(r, None) for r in direct] + [(r, via) for r, via in imported]
    reached = sorted(((r, via, roles_by_name[r].get("access") or {}) for r, via in entries),
                     key=lambda e: e[0])

    def collect(field):
        found = {}
        for role, via, access in reached:
            for name in as_list(access.get(field)):
                found.setdefault(name, []).append({"role": role, "via": via})
        return [{"name": name, "sources": found[name]} for name in sorted(found)]

    allowed = collect("srchIndexesAllowed")
    default = collect("srchIndexesDefault")
    disallowed = collect("srchIndexesDisallowed")
    # A wildcard entry that a disallowed wildcard covers only partly (* against _*) is not marked:
    # this endpoint cannot list the concrete indexes, so the page cannot say which survive.
    blocked = []
    for name in sorted(set(e["name"] for e in allowed + default)):
        by = sorted(set(s["role"] for d in disallowed if _glob_covers(d["name"], name)
                        for s in d["sources"]))
        if by:
            blocked.append({"name": name, "by": by})

    filters = [{"filter": access["srchFilter"], "source": {"role": role, "via": via}}
               for role, via, access in reached if as_text(access.get("srchFilter")).strip()]

    default_app = {"value": SYSTEM_DEFAULT_APP, "source": None, "kind": "system"}
    if as_text(user_default_app):
        default_app = {"value": as_text(user_default_app), "source": None, "kind": "user"}
    else:
        for role in direct:
            value = as_text((roles_by_name[role].get("access") or {}).get("defaultApp"))
            if value:
                default_app = {"value": value, "source": role, "kind": "role"}
                break

    return OrderedDict([
        ("roles", [{"name": r, "via": via} for r, via in entries]),
        ("unknown_roles", unknown),
        ("indexes_allowed", allowed),
        ("indexes_default", default),
        ("indexes_disallowed", disallowed),
        ("blocked", blocked),
        ("capabilities", collect("capabilities")),
        ("filters", filters),
        ("limits", OrderedDict((f, _combine_limit(reached, f)) for f in COMBINED_LIMITS)),
        ("per_role", OrderedDict(
            (f, [{"role": role, "via": via, "value": access[f]} for role, via, access in reached
                 if access.get(f) is not None]) for f in PER_ROLE_LIMITS)),
        ("default_app", default_app),
    ])


def _user_row(entry, imports, reported=True, now=0):
    content = entry.get("content") or {}
    roles = as_list(content.get("roles"))
    reason = read_only_reason(content.get("type"))
    login, login_status, login_days = last_login(content, reason is None, reported, now)
    # The roles reached through the user's own roles' imports. The "" key is a
    # stand-in for the user: no role has an empty name. Sorted, because a reason names the first
    # held role that imports the shaded one.
    with_user = dict(imports)
    with_user[""] = sorted(roles)
    reached = core._inherited_roles("", with_user, held=True)
    return {
        "name": entry["name"],
        "type": as_text(content.get("type")) or "Splunk",
        "editable": reason is None,
        "reason": reason,
        "roles": roles,
        "inherited": OrderedDict((role, why) for role, why in sorted(reached.items())
                                 if role not in roles),
        "realname": as_text(content.get("realname")),
        "email": as_text(content.get("email")),
        "tz": _current_setting(content, "tz"),
        "defaultApp": _current_setting(content, "defaultApp"),
        "defaultAppEffective": as_text(content.get("defaultApp")),
        "defaultAppSource": as_text(content.get("defaultAppSourceRole")),
        "locked_out": core._is_true(content.get("locked-out")),
        "last_login": login,
        "last_login_status": login_status,
        "last_login_days": login_days,
    }


def _field_record(name, label, kind):
    record = {"name": name, "label": label, "kind": kind}
    if kind == "text":
        record["max_length"] = SETTING_MAX_LENGTH
    if name in PAGE_PATTERNS:
        record["pattern"] = PAGE_PATTERNS[name]
    # With no zone data the server checks only the shape, so the page gets no list and does the same.
    if name == "tz" and _known_time_zones():
        record["names"] = sorted(_known_time_zones())
    return record


def build_model(user_entries, role_entries, app_names, context, now=None):
    """Shape users, roles and apps into the payload the page renders.

    ``now`` is the server's clock in epoch seconds (tests pass a fixed one): how long ago a user
    signed in is worked out here, so it agrees with splunkd's own times whatever the browser says.
    """
    now = int(time.time() if now is None else now)
    roles = sorted((e for e in role_entries if e.get("name")), key=lambda e: e["name"].lower())
    imports = dict((e["name"], as_list((e.get("content") or {}).get("imported_roles")))
                   for e in roles)
    users = sorted((e for e in user_entries if e.get("name")), key=lambda e: e["name"].lower())
    context = context or {}
    # Splunk "reports" the field when any listed user carries the key; when none does (perhaps 9.3)
    # an absent key says nothing, so no row claims "never".
    reported = any(LAST_LOGIN_FIELD in (e.get("content") or {}) for e in users)
    return {
        "can_edit": EDIT_CAPABILITY in as_list(context.get("capabilities")),
        "user_name": as_text(context.get("username")),
        "user_roles": as_list(context.get("roles")),
        "roles": [{"name": e["name"], "imported_roles": imports[e["name"]],
                   "access": role_access(e.get("content") or {})} for e in roles],
        "limits": [dict(l) for l in LIMIT_FIELDS],
        "apps": sorted(set(n for n in app_names if n), key=lambda n: n.lower()),
        "users": [_user_row(e, imports, reported, now) for e in users],
        "last_login_reported": reported,
        "server_time": now,
        "fields": [_field_record(n, label, kind) for n, label, kind in SETTINGS_FIELDS],
    }


def read_model(gateway):
    return build_model(gateway.list_users(), gateway.list_roles(),
                       [e["name"] for e in gateway.list_apps()], gateway.current_context())


# ------------------------------------------------------------------ changes

def _clean_value(field, value, position, user):
    """Validate one setting's new value; returns the text to write.

    Messages name the user and the field: the person reads them without the
    change list, and one bad value refuses the whole request.
    """
    label = "%s for user %s" % (SETTING_LABELS[field], user)
    text = core._clean_string(value, label, position, allow_empty=True)
    if CONTROL_RE.search(text):
        raise EasyAdminError("Change %d: %s contains a control character." % (position, label))
    # Before the format checks, so an over-long value is told its length, not that it is no email.
    if SETTING_KINDS[field] == "text" and len(text) > SETTING_MAX_LENGTH:
        raise EasyAdminError("Change %d: %s is %d characters; Splunk stores at most %d."
                             % (position, label, len(text), SETTING_MAX_LENGTH))
    if field == "tz" and text:
        known = _known_time_zones()
        if not TZ_RE.match(text) or (known and text not in known):
            raise EasyAdminError("Change %d: time zone %r for user %s is not a time zone name "
                                 "(such as Europe/London)." % (position, text, user))
    elif field == "email" and text and not EMAIL_RE.match(text):
        raise EasyAdminError("Change %d: email %r for user %s is not an email address."
                             % (position, text, user))
    return text


def parse_changes(raw, known_roles):
    """Validate a submitted change list and group it by user.

    Three shapes:

    * role cell: ``{"user", "field": "roles", "item": role, "grant": bool}``
    * setting:   ``{"user", "field", "value", "previous"}``, where ``previous``
      is the value the page showed when it loaded, or null for a time zone or default app that
      Splunk did not report
    * action:    ``{"user", "action": "unlock" | "force_password_change"}``

    Returns ``OrderedDict(user -> {"roles": {"grant": [...], "revoke": [...]},
    "settings": {field -> (value, previous)}, "actions": [...]})`` in
    first-seen order. Raises EasyAdminError on anything malformed, so a bad
    payload changes nothing at all.
    """
    if not isinstance(raw, list):
        raise EasyAdminError("'changes' must be a list.")
    if not raw:
        raise EasyAdminError("No changes were submitted.")
    if len(raw) > MAX_CHANGES:
        raise EasyAdminError("Too many changes in one submit (%d, limit %d)."
                             % (len(raw), MAX_CHANGES))

    known = set(known_roles)
    seen = {}
    plan = OrderedDict()
    for position, change in enumerate(raw, 1):
        if not isinstance(change, dict):
            raise EasyAdminError("Change %d is not an object." % position)
        user = core._clean_string(change.get("user"), "user", position)
        # Never a path segment that climbs, nor a line break in the audit log.
        if user in (".", "..") or CONTROL_RE.search(user):
            raise EasyAdminError("Change %d: %r is not a user name." % (position, user))
        field = change.get("field")
        if field is not None and not isinstance(field, str):
            raise EasyAdminError("Change %d: the field must be a name." % position)
        name = change.get("action")
        if (field is None) == (name is None):
            raise EasyAdminError("Change %d must name either a field or an action." % position)
        per_user = plan.setdefault(
            user, {"roles": {"grant": [], "revoke": []}, "settings": OrderedDict(), "actions": []})

        if name is not None:
            if name not in ACTIONS:
                raise EasyAdminError("Change %d: %r is not an action this app performs."
                                     % (position, name))
            if name not in per_user["actions"]:
                per_user["actions"].append(name)
        elif field == ROLE_FIELD:
            item = core._clean_string(change.get("item"), "item", position, of=" of roles for user %s" % user)
            grant = change.get("grant")
            if not isinstance(grant, bool):
                raise EasyAdminError("Change %d: grant must be true or false." % position)
            # splunkd drops an unknown role from the list and still answers
            # 200, so a typo would look like success. Only grants are checked:
            # revoking a name that no longer exists changes nothing.
            if grant and item not in known:
                raise EasyAdminError("Change %d: role %s does not exist." % (position, item))
            key = (user, item)
            if key in seen:
                if seen[key] != grant:
                    raise EasyAdminError("Change %d both grants and revokes %s for user %s."
                                         % (position, item, user))
                continue  # An exact repeat is harmless; apply it once.
            seen[key] = grant
            per_user["roles"]["grant" if grant else "revoke"].append(item)
        elif field in SETTING_KINDS:
            value = _clean_value(field, change.get("value"), position, user)
            previous = change.get("previous")
            # A null says the setting was not reported, so it must be said, not left out.
            unreported = previous is None and "previous" in change and field in WITHHELD_FIELDS
            if not unreported:
                if not isinstance(previous, str) or len(previous) > MAX_VALUE_LENGTH:
                    raise EasyAdminError("Change %d: previous must be the value the page loaded."
                                         % position)
                core.refuse_unencodable(previous, "Change %d: the previous value of %s for user %s"
                                        % (position, SETTING_LABELS[field], user))
            if field in per_user["settings"]:
                raise EasyAdminError("Change %d sets %s on user %s twice." % (position, field, user))
            per_user["settings"][field] = (value, previous)
        else:
            raise EasyAdminError("Change %d: %r is not a user attribute this app edits."
                                 % (position, field))

    return OrderedDict(
        (user, entry) for user, entry in plan.items()
        if entry["roles"]["grant"] or entry["roles"]["revoke"] or entry["settings"]
        or entry["actions"])


def _withheld(content):
    """True when splunkd left this user's time zone and default app out for this account.

    All three keys must be missing, as was observed: a Splunk version that merely omits an unset
    ``tz`` must not lock the field for a full administrator. Presence, not value.
    """
    return not any(key in content for key in ("tz", "defaultApp", "defaultAppIsUserOverride"))


def _current_setting(content, field):
    """The user's own value of a setting as text, or None when Splunk did not report it."""
    if field in WITHHELD_FIELDS and _withheld(content):
        return None
    if field == "defaultApp":
        # Only the user's own value; otherwise the page showed "" (inherited).
        if core._is_true(content.get("defaultAppIsUserOverride")):
            return as_text(content.get("defaultApp"))
        return ""
    return as_text(content.get(field))


def _plan_user_update(content, entry):
    """Work out what to write for one user.

    Returns ``(postargs, conflicts, withheld, roles_wanted)``: ``postargs`` maps
    each field to its new value (only those that change), ``conflicts`` lists
    settings changed by someone else since the page loaded, ``withheld`` those
    the page loaded a value of that Splunk no longer reports, and
    ``roles_wanted`` is the role list being written, or None.
    """
    postargs = OrderedDict()
    roles_wanted = None
    delta = entry["roles"]
    if delta["grant"] or delta["revoke"]:
        current = as_list(content.get("roles"))
        wanted = core.apply_delta(current, delta["grant"], delta["revoke"])
        if set(wanted) != set(current):
            postargs["roles"] = wanted
            roles_wanted = wanted

    conflicts = []
    withheld = []
    for field, (value, previous) in entry["settings"].items():
        current = _current_setting(content, field)
        if current is None and previous is not None:
            withheld.append(field)
        elif current != previous:
            conflicts.append(field)
        elif value != current:
            postargs[field] = value

    for name in entry["actions"]:
        if name == "unlock" and core._is_true(content.get("locked-out")):
            postargs["locked-out"] = "0"
        elif name == "force_password_change":
            postargs["force-change-pass"] = "1"
    return postargs, conflicts, withheld, roles_wanted


def _audit_summary(postargs):
    # Field names and role lists only: an email or a name is personal data,
    # and the password fields are never written at all.
    summary = OrderedDict()
    for field, value in postargs.items():
        summary[field] = value if field == "roles" else True
    return json.dumps(summary, sort_keys=True)


def _submit_one(gateway, user, entry, caller):
    """Apply one user's changes; returns the result dict."""
    try:
        content = gateway.get_user(user)
        # The type is read again here: a page that says "editable" is not trusted.
        reason = read_only_reason(content.get("type"))
        if reason:
            logger.warning("user=%s target=%s refused: %s", caller, user, reason)
            return {"user": user, "status": "error", "message": reason}
        postargs, conflicts, withheld, roles_wanted = _plan_user_update(content, entry)
        if withheld:
            # Splunk would answer the write with "not supported by this handler".
            return {"user": user, "status": "error", "message":
                    "Nothing was saved for this user: Splunk no longer reports their %s to your "
                    "account." % " and ".join(SETTING_LABELS[f] for f in withheld)}
        if conflicts:
            return {"user": user, "status": "error", "message":
                    "Changed elsewhere since the page loaded: %s. Reload and try again."
                    % ", ".join(conflicts)}
        if roles_wanted is not None and not roles_wanted:
            return {"user": user, "status": "error", "message":
                    "A user must keep at least one role."}
        if not postargs:
            return {"user": user, "status": "unchanged",
                    "message": "User already matched the requested state."}
        try:
            gateway.update_user(user, postargs)
        except GatewayError as error:
            logger.warning("user=%s target=%s update refused: status=%s %s",
                           caller, user, error.status, error)
            return {"user": user, "status": "error", "message": str(error)}
        # An audit trail of who changed which user, in the app's own log. It is
        # written as soon as the write has gone through, before anything is
        # checked, so a failed read-back cannot leave a change unrecorded.
        logger.info("user=%s target=%s updated %s", caller, user, _audit_summary(postargs))
        if roles_wanted is not None:
            try:
                actual = as_list(gateway.get_user(user).get("roles"))
            except GatewayError as error:
                # "Not found" is an answer. Anything else means only that the check could not be
                # made: reporting the save as failed would tell the person a role was not granted
                # when Splunk accepted it. The note is kept out of the audit shape, or Recent
                # changes would add a Not applied row beside the Applied one.
                if error.status == 404:
                    raise
                logger.warning("The user %s was saved by %s but could not be read back: %s",
                               json.dumps(user), caller, CONTROL_RE.sub(" ", str(error)))
                return {"user": user, "status": "updated", "message":
                        "Saved, but Splunk could not be asked for the user's roles to check them "
                        "(%s). Reload to see what Splunk holds." % error}
            missing = [r for r in roles_wanted if r not in actual]
            unexpected = [r for r in actual if r not in roles_wanted]
            if missing or unexpected:
                logger.warning("user=%s target=%s roles not as written: missing=%s unexpected=%s",
                               caller, user, ", ".join(missing), ", ".join(unexpected))
                detail = []
                if missing:
                    detail.append("not applied: %s" % ", ".join(missing))
                if unexpected:
                    detail.append("not expected: %s" % ", ".join(unexpected))
                return {"user": user, "status": "error", "message":
                        "Splunk did not apply the roles as written (%s)." % "; ".join(detail)}
    except GatewayError as error:
        logger.warning("user=%s target=%s failed: status=%s %s", caller, user, error.status, error)
        return {"user": user, "status": "error", "message": str(error)}
    return {"user": user, "status": "updated", "message": ""}


def submit_changes(gateway, raw_changes, user="unknown"):
    """Apply a validated change list, one write per user.

    Role changes are deltas: each user is re-read just before the write, so a
    role granted elsewhere since the page loaded is kept. A setting carries the
    value the page loaded and is refused for that user if it has changed since.
    splunkd has no transaction across users, so every user is attempted and
    reported on its own; one refusal does not stop the rest.
    """
    known_roles = [e["name"] for e in gateway.list_roles()]
    plan = parse_changes(raw_changes, known_roles)
    results = [_submit_one(gateway, target, entry, user) for target, entry in plan.items()]
    return {
        "results": results,
        "updated": sum(1 for r in results if r["status"] == "updated"),
        "unchanged": sum(1 for r in results if r["status"] == "unchanged"),
        "failed": sum(1 for r in results if r["status"] == "error"),
    }


def handle_request(method, body, gateway, user="unknown"):
    """Route one REST call. Returns ``(http_status, json_serialisable_payload)``."""
    method = (method or "").upper()
    try:
        if method == "GET":
            return 200, read_model(gateway)
        if method == "POST":
            # Before anything is read or parsed: any signed-in user can reach this endpoint.
            core.check_request_size(body, user=user, page="users")
            return 200, submit_changes(gateway, extract_changes(body), user=user)
        return 405, error_payload("Method %s is not supported." % method)
    except EasyAdminError as error:
        return error.status, error_payload(str(error))
    except GatewayError as error:
        return error.status, error_payload(str(error))
