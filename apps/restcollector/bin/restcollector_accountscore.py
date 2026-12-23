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

"""The REST endpoint behind accounts: list, read, create, change and delete.

No splunklib import, so it is unit tested without Splunk. The calls to splunkd
are in restcollector_accounts (the SDK adapter, the ``gateway`` here), the
endpoint's script is restcollector_accounts_rest.

Secrets are write-only: a response is built from the account's conf stanza and
from the *names* of its secrets only, so no value can reach it. One value is read:
an update that says an HMAC key is base64 or hex without giving a key checks the
stored one (``_check_stored_hmac_key``), which is never answered or logged. The stanza holds
the settings and, for a service account key, which account and key it is (not
secret, written here from the key file). A value in a
request is registered with a per-request ``Redactor`` before anything is
logged. Every setting is checked by ``auth_core.parse_account``, the same
definition the input uses.

Must remain valid on Python 3.9 as well as 3.13.
"""

import json
import re

import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_statecore as statecore
from restcollector_statecore import RequestError, error_payload

MAX_REQUEST_BYTES = 256 * 1024
MAX_SECRET_CHARS = 8192
MAX_NAMED_SECRETS = 20
MAX_LISTED_COLLECTORS = 10
SECRET_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")

ACTIONS = ("create", "update", "delete")
BASE_KEYS = ("action", "name", "authentication", "secrets") + auth_core.TYPE_SECRET_NAMES
FORBIDDEN = ("Only the admin and sc_admin roles, or a role with the admin_all_objects "
             "capability, can see and change accounts.")
NO_SESSION = "Sign in to Splunk to see or change accounts."


# ------------------------------------------------------------------ input

def _printable(text):
    return statecore._printable(text)


def _unstorable(text):
    """A NUL or an unpaired surrogate: JSON can carry both, and neither can be
    stored or encoded to UTF-8 later (the failure would come at write time)."""
    return "\x00" in text or any("\ud800" <= c <= "\udfff" for c in text)


def _walk_unstorable(value):
    if isinstance(value, str):
        return _unstorable(value)
    if isinstance(value, dict):
        return any(_unstorable(k) or _walk_unstorable(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_walk_unstorable(v) for v in value)
    return False


def parse_body(body, limit=MAX_REQUEST_BYTES):
    """The POST body as a dict, or ``RequestError`` (400, or 413 over ``limit`` bytes)."""
    if body is None or body == "":
        raise RequestError(400, "Send a JSON object with an action.")
    if isinstance(body, bytes):
        size = len(body)
    elif isinstance(body, str):
        size = len(body.encode("utf-8", "replace"))
    else:
        size = 0
    if size > limit:
        raise RequestError(413, "The request is %d bytes; at most %d are accepted. Send shorter "
                                "values." % (size, limit))
    try:
        data = json.loads(body) if isinstance(body, (str, bytes)) else body
    except (ValueError, RecursionError):
        raise RequestError(400, "The request body is not valid JSON.")
    if not isinstance(data, dict):
        raise RequestError(400, "The request body must be a JSON object.")
    return data


def _check_keys(data, action):
    allowed = set(BASE_KEYS) | set(auth_core.ACCOUNT_SETTING_NAMES)
    if action == "delete":
        allowed = {"action", "name"}
    for key in data:
        if key in auth_core.KEY_IDENTITY_NAMES:
            # Taken from a request, the identity shown could differ from the stored key.
            raise RequestError(400, "%s is written by the endpoint from the key file and cannot be "
                                    "sent; leave it out." % key)
        if key not in allowed:
            # The key is the caller's own text: print only what is safe to show.
            raise RequestError(400, "%s is not a setting of an account." % (
                _printable(key)[:64] if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key) else "A key"))
        if _unstorable(key):
            raise RequestError(400, "A key holds a character that cannot be stored.")
    for key, value in data.items():
        if _walk_unstorable(value):
            raise RequestError(400, "%s holds a character that cannot be stored (a NUL or an "
                                    "unpaired surrogate); remove it." % key)


def _text_setting(data, name):
    value = data.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RequestError(400, "%s must be text." % name)
    return value.strip()


def _secret_value(value, field):
    if not isinstance(value, str):
        raise RequestError(400, "%s must be text." % field)
    if len(value) > MAX_SECRET_CHARS:
        raise RequestError(400, "%s must be at most %d characters." % (field, MAX_SECRET_CHARS))
    return value


def _named_secrets(data, auth, given):
    """``{name: text | None}`` of the request's ``secrets`` (a value sets it,
    "" keeps it, null deletes it). A type secret is set with its own field and
    refused here, except a null for one the type works without, which deletes it
    (``given``, the type secrets the request sets, must not hold it too)."""
    named = data.get("secrets")
    if named is None:
        return {}
    if not isinstance(named, dict):
        raise RequestError(400, "secrets must be an object of secret names and values.")
    # A type secret is not a named one, so deleting it takes none of their places.
    count = sum(1 for field in named if field not in auth_core.TYPE_SECRET_NAMES)
    if count > MAX_NAMED_SECRETS:
        raise RequestError(400, "secrets holds %d entries; at most %d are accepted."
                           % (count, MAX_NAMED_SECRETS))
    for field, value in named.items():
        if not SECRET_NAME.match(field):
            raise RequestError(400, "A secret name must be 1 to 128 letters, digits, . _ or -.")
        if field in auth_core.TYPE_SECRET_NAMES:
            if value is None and field in auth_core.optional_secrets(auth):
                if field in given:
                    raise RequestError(400, "%s is both set and deleted in this request; send "
                                            "only one of the two." % field)
                continue
            raise RequestError(400, "secrets.%s is set with the %s field, not in secrets."
                               % (field, field))
        if value is not None:
            _secret_value(value, "secrets." + field)
    return named


def _account_settings(data):
    """``(auth, raw, given)`` for a create or an update: the settings, parsed
    with the input's own definition, and the type secrets the request carries
    (``{name: text}``, canonical for a service account key)."""
    raw = {"authentication": _text_setting(data, "authentication")}
    for field in auth_core.ACCOUNT_SETTING_NAMES:
        raw[field] = _text_setting(data, field)
    try:
        auth = auth_core.parse_account(raw)
    except core.SettingError as exc:
        raise RequestError(400, str(exc))
    if auth.type == "token":
        raw["token_location"] = auth.token_location
        if auth.token_location == "body":
            # Not read for a body token, so not kept either.
            raw["auth_header"] = raw["authorize_expression"] = ""
    if auth.type == "google_service_account":
        # The normalised text is stored, so the conf never holds a newline or a double space.
        raw["scopes"] = " ".join(auth.scopes)
        raw["subject"] = auth.subject
    if auth.type == "oauth":
        # Stored as the words the conf spec names, whatever the caller typed (yes, 1, ON).
        raw["rotate_refresh_token"] = "true" if auth.rotate else "false"
        raw["client_authentication"] = auth.client_authentication
        # The setting of the method that is not chosen is not read, so not kept either.
        raw["client_id"] = auth.client_id
        if auth.client_authentication == "basic":
            raw["client_secret_param"] = ""
    if auth.type == "hmac":
        # The words the conf spec names, whatever the caller typed (SHA512, Base64).
        raw["hmac_algorithm"] = auth.hmac_algorithm
        raw["hmac_encoding"] = auth.hmac_encoding
        raw["hmac_key_encoding"] = auth.hmac_key_encoding
    given = {}
    for field in auth_core.TYPE_SECRET_NAMES:
        value = data.get(field)
        if value is not None:
            _secret_value(value, field)
        if value:
            given[field] = value
    return auth, raw, given


def _stored_settings(auth, raw, clear):
    """The conf keys to write: the chosen type's settings. ``clear`` adds an
    empty value for every other key, so a change of type leaves nothing of the
    old type behind."""
    used = auth_core.ACCOUNT_SETTINGS[auth.type]
    values = {"authentication": auth.type}
    for field in auth_core.ACCOUNT_SETTING_NAMES:
        if field in used:
            if raw.get(field) or clear:
                values[field] = raw.get(field, "")
        elif clear:
            values[field] = ""
    return values


# ----------------------------------------------------------------- schema

def account_schema():
    """What the account form needs to draw and check an account as it is typed:
    the types, each with its settings and secrets (label, help, limits, kind,
    whether required), and the rules for a name. Built from ``auth_core``, the
    same tables ``parse_account`` reads, so the page and the endpoint cannot
    disagree. Holds no secret value."""
    types = []
    for kind in core.AUTH_TYPES:
        label, text = auth_core.AUTH_TYPE_LABELS[kind]
        settings = []
        for field in auth_core.ACCOUNT_SETTINGS[kind]:
            entry = auth_core.field_for(kind, field)
            entry["name"] = field
            entry["required"] = field in auth_core.REQUIRED_SETTINGS[kind]
            settings.append(entry)
        secrets = []
        for field in auth_core.TYPE_SECRETS[kind]:
            entry = dict(auth_core.SECRET_FIELDS[field])
            entry["name"] = field
            entry["required"] = field in auth_core.SECRET_REQUIRED.get(kind, ())
            # Not the same as "not required": a sign-in account's password is usually needed.
            entry["deletable"] = field in auth_core.OPTIONAL_SECRETS.get(kind, ())
            entry.setdefault("kind", "password")
            entry["max_chars"] = MAX_SECRET_CHARS
            secrets.append(entry)
        types.append({"id": kind, "label": label, "help": text, "settings": settings,
                      "secrets": secrets})
    return {
        "name_rule": core.ACCOUNT_NAME_RULE, "name_max": 64,
        "name_pattern": core.ACCOUNT_NAME.pattern.replace("\\Z", ""),
        "reserved_names": [core.RESERVED_ACCOUNT_NAME],
        "secret_name_pattern": SECRET_NAME.pattern.replace("\\Z", ""),
        "secret_name_rule": "must be 1 to 128 letters, digits, . _ or -",
        "max_named_secrets": MAX_NAMED_SECRETS, "max_secret_chars": MAX_SECRET_CHARS,
        "header_name_pattern": core.HEADER_NAME.pattern,
        "types": types,
    }


# ----------------------------------------------------------------- output

def to_public(name, settings, secret_names):
    """The account as a response shows it. Built from settings and secret
    *names* only: no value is passed in, so none can come out."""
    kind = (settings.get("authentication") or "none").strip().lower()
    if kind not in auth_core.ACCOUNT_SETTINGS:
        kind = "none"
    view = {"name": name, "authentication": kind}
    for field in auth_core.ACCOUNT_SETTINGS[kind]:
        view[field] = settings.get(field) or ""
    for field in auth_core.TYPE_SECRETS[kind]:
        view[field + "_set"] = field in secret_names
    if kind == "google_service_account":
        # An identity with no key beside it would mislead. Blank means "not recorded" (a key
        # saved by an earlier version, or a save that failed part way).
        held = "service_account_key" in secret_names
        for field in auth_core.KEY_IDENTITY_NAMES:
            view[field] = (settings.get(field) or "") if held else ""
    view["secret_names"] = sorted(secret_names)
    return view


def _used_text(name, collectors):
    shown = ", ".join(collectors[:MAX_LISTED_COLLECTORS])
    more = len(collectors) - MAX_LISTED_COLLECTORS
    return ("The account %s is used by %d collector%s: %s%s. Change %s account or delete %s "
            "first." % (name, len(collectors), "" if len(collectors) == 1 else "s", shown,
                        " and %d more" % more if more > 0 else "",
                        "its" if len(collectors) == 1 else "their",
                        "it" if len(collectors) == 1 else "them"))


# --------------------------------------------------------------- the calls

def _path_name(name):
    """The account's name, or a 400 that says what a name may be (the text never
    holds the name itself)."""
    try:
        return core.check_account_name(name, "name")
    except core.SettingError as exc:
        raise RequestError(400, str(exc))


def _held(gateway, name):
    return set(gateway.secret_names(name))


def _get_one(name, gateway):
    name = _path_name(name)
    settings = gateway.read(name)
    if settings is None:
        raise RequestError(404, "No account named %s. Create it first, or check the name." % name)
    return 200, {"account": to_public(name, settings, _held(gateway, name))}


def _get_all(gateway):
    accounts = gateway.all()
    secrets = gateway.all_secret_names()
    listed = [to_public(name, settings, secrets.get(name, set()))
              for name, settings in sorted(accounts.items())]
    if not listed:
        # splunkd answers a role the accounts conf is hidden from with an empty
        # list, so an empty answer is checked against who asked.
        raise _Empty()
    return 200, {"accounts": listed, "schema": account_schema()}


class _Empty(Exception):
    pass


def _check_type_secrets(auth, given, held):
    """Refuse a type secret the type does not use, and a missing one it needs.
    Returns ``(checked, identity)``: ``given`` with a service account key in its canonical
    form, and the conf values that say which account and key it is (``None`` without one)."""
    needed = auth_core.required_secrets(auth)
    allowed = needed + auth_core.optional_secrets(auth)
    for field in sorted(given):
        if field in allowed:
            continue
        label = auth_core.SECRET_FIELDS[field]["label"]
        if field == "password":
            raise RequestError(400, "password: a %s account does not use a password%s."
                               % (auth.type, " in its sign-in (login_body and auth_request_headers "
                                             "do not use ${password})" if auth.type == "login" else ""))
        # The label mid-sentence, with its initials kept ("an API token", "an HMAC key").
        what = label.split(" (")[0]
        if what.split()[0].isupper():
            what = "an " + what
        else:
            what = "a " + what.lower()
        raise RequestError(400, "%s: a %s account does not use %s." % (field, auth.type, what))
    for field in needed:
        if field not in given and field not in held:
            raise RequestError(400, "%s is required for %s%s: set it with the %s field."
                               % (field, auth.type,
                                  " (its login_body or auth_request_headers uses ${password})"
                                  if auth.type == "login" else "", field))
    checked = dict(given)
    identity = None
    if "api_token" in checked:
        try:
            # Stored trimmed, and refused now rather than at the first run.
            checked["api_token"] = auth_core.check_api_token(
                auth, checked["api_token"], lambda name: core.SAMPLE_VALUE)
        except core.SettingError as exc:
            raise RequestError(400, str(exc))
    if "hmac_key" in checked:
        try:
            auth_core.decode_hmac_key(auth.hmac_key_encoding, checked["hmac_key"])
        except core.SettingError as exc:
            raise RequestError(400, str(exc))
        if auth.hmac_key_encoding != "text":
            # A text key is kept exactly as typed: its spaces are part of it.
            checked["hmac_key"] = checked["hmac_key"].strip()
    if "service_account_key" in checked:
        try:
            key, checked["service_account_key"] = auth_core.parse_service_account_key(
                checked["service_account_key"])
        except core.SettingError as exc:
            raise RequestError(400, str(exc))
        identity = dict(zip(auth_core.KEY_IDENTITY_NAMES, (key.client_email, key.key_id)))
    return checked, identity


def _check_stored_hmac_key(name, auth, gateway, redactor):
    """Refuse a save that says the stored HMAC key is base64 or hex when it is not: the save
    that gives no key is the only one that can leave the two apart, and the first run would fail."""
    stored = gateway.read_secret(name, "hmac_key")
    if stored is None:
        raise RequestError(400, "hmac_key is required for hmac: set it with the hmac_key field.")
    redactor.add(stored)
    try:
        auth_core.decode_hmac_key(auth.hmac_key_encoding, stored)
    except core.SettingError as exc:
        raise RequestError(400, "hmac_key: the stored key %s" % exc.message)


def _create(data, gateway, audit, redactor):
    name = _path_name(data.get("name"))
    if any(existing.lower() == name.lower() for existing in gateway.all()):
        raise RequestError(409, "An account named %s already exists (names are compared ignoring "
                                "case). Choose another name or change that account." % name)
    auth, raw, given = _account_settings(data)
    named = {field: value for field, value in _named_secrets(data, auth, given).items() if value}
    _register(redactor, given, named)
    given, identity = _check_type_secrets(auth, given, set())
    _register(redactor, given, {})

    gateway.create(name, _stored_settings(auth, raw, clear=False))
    written = []
    try:
        for field, value in sorted(given.items()) + sorted(named.items()):
            gateway.write_secret(name, field, value)
            written.append(field)
    except auth_core.AccountStoreError as error:
        _roll_back(gateway, name, written)
        audit("could not create account %s: the store answered HTTP %d" % (name, error.status))
        raise RequestError(503, "The account %s was not created: its secrets could not be "
                                "saved%s. Nothing was kept; try again." % (
                                    name, " (HTTP %d)" % error.status if error.status else ""))
    if identity:
        # Only now, so a roll-back that fails too never leaves it beside another key. The account
        # is complete without it: it reads as "not recorded" until the key is saved again.
        try:
            gateway.update(name, identity)
        except auth_core.AccountStoreError as error:
            audit("could not record which key account %s holds: the store answered HTTP %d"
                  % (name, error.status))
    audit("created account %s (%s%s)" % (name, auth.type, _secrets_text(written)))
    return 201, {"account": to_public(name, gateway.read(name) or {}, set(written))}


def _roll_back(gateway, name, written):
    """Undo a create whose secrets failed. Each step is tried on its own: one
    that fails too is left for the next create of the name to overwrite."""
    for field in written:
        try:
            gateway.delete_secret(name, field)
        except auth_core.AccountStoreError:
            pass
    try:
        gateway.delete(name)
    except auth_core.AccountStoreError:
        pass


def _secrets_text(fields):
    return "; secrets set: %s" % ", ".join(sorted(fields)) if fields else ""


def _register(redactor, given, named):
    """Before anything is logged or answered: every secret value of the request."""
    for value in list(given.values()) + list(named.values()):
        redactor.add(value)
        if isinstance(value, str) and "private_key" in value:
            # A key file: its key, and the lines of it, are what a message could hold.
            try:
                pem = json.loads(value)["private_key"]
            except (ValueError, KeyError, TypeError, RecursionError):
                continue
            if isinstance(pem, str):
                redactor.add(pem)
                redactor.add(pem.strip())
                lines = auth_core._pem_lines(pem)
                for line in lines:
                    redactor.add(line)
                redactor.add("".join(lines))


def _token_servers(settings):
    """Where an OAuth account's tokens come from: the token URL and the refresh URL (blank: the
    token URL), as the conf holds them."""
    login = (settings.get("login_url") or "").strip()
    return login, (settings.get("refresh_url") or "").strip() or login


def _update(name, data, gateway, audit, redactor):
    name = _path_name(name)
    if data.get("name") not in (None, name):
        raise RequestError(400, "An account cannot be renamed. Create the new name and delete "
                                "this one.")
    previous = gateway.read(name)
    if previous is None:
        raise RequestError(404, "No account named %s. Create it first, or check the name." % name)
    auth, raw, given = _account_settings(data)
    named = _named_secrets(data, auth, given)
    held = _held(gateway, name)
    _register(redactor, given, {k: v for k, v in named.items() if v})
    given, identity = _check_type_secrets(auth, given, held)
    _register(redactor, given, {})
    # Before the first write, so a refused save changes nothing.
    if auth.type == "hmac" and auth.hmac_key_encoding != "text" and "hmac_key" not in given:
        _check_stored_hmac_key(name, auth, gateway, redactor)

    # Only what this type keeps under its own name is a type secret: a named
    # secret that happens to share the name of another type's secret is the
    # admin's, and a save never deletes it.
    wanted = set(auth_core.required_secrets(auth)) | set(auth_core.optional_secrets(auth))
    old = (previous.get("authentication") or "none").strip().lower()
    if old not in auth_core.TYPE_SECRETS:
        old = "none"
    # The secrets of the type it had, that this type does not keep: deleted by
    # this save, so not counted against the named-secret limit either.
    dropped = held & set(auth_core.TYPE_SECRETS[old]) - wanted - set(named)
    # A null in secrets for an optional type secret (_named_secrets lets no other value of one
    # through).
    asked = set(auth_core.optional_secrets(auth)) & set(named)
    for field in asked:
        del named[field]
    # A refresh token was issued by one server: when the account now points at another, it is
    # not kept (and so never sent there), unless this save sets a new one.
    stale = ("refresh_token" in held and "refresh_token" not in given and "refresh_token" not in asked
             and old == "oauth" and auth.type == "oauth"
             and _token_servers(previous) != _token_servers(raw))
    first = (asked & held) | ({"refresh_token"} if stale else set())
    keep_named = held - set(auth_core.TYPE_SECRETS[auth.type]) - dropped
    after =(keep_named - {f for f, v in named.items() if v is None}) | {f for f, v in named.items() if v}
    if len(after) > MAX_NAMED_SECRETS:
        raise RequestError(400, "An account holds at most %d named secrets; delete some first "
                                "(a null value in secrets deletes one)." % MAX_NAMED_SECRETS)

    settings = _stored_settings(auth, raw, clear=True)
    # The conf and the secret store cannot be written together, so a save that fails part way
    # may only leave "not recorded": blank the identity before the key can change, and write the
    # new one only once the new key is stored. Only a google account keeping its key keeps it.
    # (Two key saves of one account at the same moment can still cross: nothing here locks.)
    if identity or not (auth.type == old == "google_service_account"):
        settings.update(dict.fromkeys(auth_core.KEY_IDENTITY_NAMES, ""))
    changed = []
    # Before the settings: a token whose deletion fails must not stay beside settings that name
    # another server, where the next save would see no change of server and keep it. The account
    # works without these, so losing one to a save that then fails costs a token request at most.
    for field in sorted(first):
        gateway.delete_secret(name, field)
        changed.append("deleted " + field + (" (the token URL changed)" if stale else ""))
    try:
        gateway.update(name, settings)
    except auth_core.AccountStoreError:
        if changed:
            audit("%s of account %s but could not save its settings" % (", ".join(changed), name))
        raise
    try:
        for field in sorted(dropped):
            gateway.delete_secret(name, field)
            changed.append("deleted " + field)
        for field, value in sorted(given.items()):
            gateway.write_secret(name, field, value)
            changed.append("%s set" % field)
        for field, value in sorted(named.items()):
            if value is None:
                if field in held:
                    gateway.delete_secret(name, field)
                    changed.append("deleted " + field)
            elif value:
                gateway.write_secret(name, field, value)
                changed.append("%s set" % field)
    except auth_core.AccountStoreError as error:
        audit("changed the settings of account %s%s but its secrets failed: the store answered "
              "HTTP %d" % (name, " (%s)" % ", ".join(changed) if changed else "", error.status))
        raise RequestError(503, "The settings of %s were saved but its secrets could not all be "
                                "changed%s. Open the account and save it again."
                           % (name, " (HTTP %d)" % error.status if error.status else ""))
    if identity:
        try:
            gateway.update(name, identity)
        except auth_core.AccountStoreError as error:
            audit("changed account %s (%s; %s) but could not record which key is stored: the "
                  "store answered HTTP %d" % (name, auth.type, ", ".join(changed), error.status))
            raise RequestError(503, "The settings and secrets of %s were saved, but which service "
                                    "account and key are now stored could not be recorded%s. Paste "
                                    "or choose the key file again and save to record it."
                               % (name, " (HTTP %d)" % error.status if error.status else ""))
    audit("changed account %s (%s%s)" % (name, auth.type, "; " + ", ".join(changed) if changed else ""))
    return 200, {"account": to_public(name, gateway.read(name) or {}, _held(gateway, name))}


def _delete(name, gateway, audit):
    name = _path_name(name)
    if gateway.read(name) is None:
        raise RequestError(404, "No account named %s. Create it first, or check the name." % name)
    users = gateway.collectors_using(name)
    if users:
        audit("was refused deleting account %s: %d collector%s use it"
              % (name, len(users), "" if len(users) == 1 else "s"))
        error = RequestError(409, _used_text(name, users))
        error.collectors = users
        raise error
    for field in sorted(_held(gateway, name)):
        gateway.delete_secret(name, field)
    gateway.delete(name)
    audit("deleted account %s" % name)
    return 200, {"deleted": name}


def _privileged(gateway):
    """True, False, or None when the caller could not be looked up."""
    try:
        context = gateway.caller()
    except auth_core.AccountStoreError:
        return None
    return statecore.holds_state_access(context) if isinstance(context, dict) else None


def handle_request(method, name, body, gateway, user="unknown", log=None):
    """``(status, payload)`` for one request, never raising for a request the
    caller got wrong. ``name`` is the account's name from the path (``None`` for
    the collection). ``gateway`` is ``restcollector_accounts.Accounts``;
    ``log(text)`` receives the audit line, never a value.

    splunkd does not answer a role the accounts are hidden from with 403: the
    conf and the secrets are hidden from it, so a read fails or comes back
    empty and a stanza looks missing. So when the store fails or nothing is
    found, the caller is looked up and one without admin or sc_admin is told
    that, whatever the store said.
    """
    redactor = auth_core.Redactor()

    def audit(text):
        if log is not None:
            log(redactor.redact("accounts endpoint: %s %s" % (_printable(str(user)), text)))

    def forbidden(why):
        audit("was refused: %s and the caller holds neither admin nor sc_admin" % why)
        return 403, error_payload(FORBIDDEN)

    try:
        if method == "GET":
            return _get_one(name, gateway) if name else _get_all(gateway)
        if method != "POST":
            return 405, error_payload("Use GET to read accounts and POST to create, change or "
                                      "delete one.")
        data = parse_body(body)
        action = data.get("action")
        if action not in ACTIONS:
            raise RequestError(400, "action must be create, update or delete.")
        if (action == "create") != (name is None):
            raise RequestError(400, "Post create to /accounts, and update or delete to "
                                    "/accounts/<name>.")
        _check_keys(data, action)
        if action == "create":
            return _create(data, gateway, audit, redactor)
        if action == "update":
            return _update(name, data, gateway, audit, redactor)
        if set(data) - {"action", "name"} or data.get("name") not in (None, name):
            raise RequestError(400, "A delete takes only the action.")
        return _delete(name, gateway, audit)
    except _Empty:
        if _privileged(gateway) is False:
            return forbidden("nothing was found")
        return 200, {"accounts": [], "schema": account_schema()}
    except RequestError as error:
        if error.status == 404 and _privileged(gateway) is False:
            return forbidden("nothing was found")
        payload = error_payload(error.message)
        if getattr(error, "collectors", None):
            payload["collectors"] = error.collectors
        return error.status, payload
    except auth_core.AccountStoreError as error:
        privileged = True if error.status == 403 else _privileged(gateway)
        if error.status == 403 or privileged is False:
            return forbidden("the store answered HTTP %d" % error.status)
        if error.status == 409:
            return 409, error_payload("That account already exists. Choose another name or "
                                      "change the existing account.")
        audit("failed: the store answered HTTP %d" % error.status)
        return 503, error_payload("The accounts could not be read or saved%s; check that Splunk "
                                  "is running and try again."
                                  % (" (HTTP %d)" % error.status if error.status else ""))
