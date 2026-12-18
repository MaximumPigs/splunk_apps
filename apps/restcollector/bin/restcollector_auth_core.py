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

"""Pure logic of authentication for the restcollector input: ``none``,
``basic``, ``login`` and ``google_service_account``, as the settings of an
account.

An account is defined once (restcollector_accounts.conf and the secrets in
storage/passwords) and each collector names one. ``parse_account`` is the one
definition of a valid account: the REST endpoint and the input both use it.

No splunklib import and no I/O of its own: reading a secret and sending a
request are injected, so every path is unit tested offline. Python 3.9 as
well as 3.13.

Rules that run through the module:

* Every error here has fixed text (``safe_text``). None holds a password, a
  token, a header value or any part of a response.
* Every secret, token and credential header that is read or built is
  registered with the ``Redactor``, which masks it (and its URL-encoded, JSON
  and base64 forms) in each log record and each event.
* The Google key's private key, the signed JWT and the access token are
  registered with the ``Redactor`` before anything is sent, and the signer is
  this module's own standard-library code (no third-party library).
* A token or any other value that came from a response is only ever a value in
  a template's context. ``render`` never parses its output, so ``${...}``
  inside a token stays literal text.
"""

import base64
import hashlib
import json
import logging
import math
import re
import secrets
import time
import urllib.parse
from collections import namedtuple

import restcollector_core as core
import restcollector_template_core as template

# ---------------------------------------------------------------- limits

APP = "restcollector"
# One realm per account keeps the secrets of two accounts apart, and deleting an
# account's secrets is one filter on the realm.
REALM_PREFIX = "restcollector_account_"
DEFAULT_AUTH_HEADER = "Authorization"
DEFAULT_AUTHORIZE = "Bearer ${token}"
DEFAULT_LOGIN_BODY = "username=${username|urlencode}&password=${password|urlencode}"
MAX_TOKEN_LENGTH = 8192
MAX_LOGIN_RESPONSE_BYTES = 1024 * 1024
MAX_USERNAME_LENGTH = 256
MAX_SCOPES_LENGTH = 4096
MAX_SCOPES = 50
MAX_SUBJECT_LENGTH = 254
# The token request answer: a token is a few KiB, so anything bigger is not one.
MAX_TOKEN_RESPONSE_BYTES = 64 * 1024
MAX_TOKEN_ERROR_BYTES = 4096
# Masking a 1 to 3 character value everywhere would corrupt the text it is
# found in, so a shorter secret is not masked (the README says so).
MIN_REDACT_LENGTH = 4
MASK = "********"
# Set by the request itself, as in core.REFUSED_HEADERS.
HOP_BY_HOP = ("host", "content-length", "transfer-encoding", "connection")

# The settings an account of each type reads; the others are cleared when stored.
# The types still to be built add theirs here.
ACCOUNT_SETTINGS = {
    "none": (),
    "basic": ("username",),
    "login": ("username", "login_url", "login_body", "token_from_header", "token_attribute",
              "auth_header", "authorize_expression", "auth_request_headers"),
    "google_service_account": ("scopes", "subject"),
}
ACCOUNT_SETTING_NAMES = tuple(sorted({n for names in ACCOUNT_SETTINGS.values() for n in names}))
# The secret each type keeps under its own name (reported as ``<name>_set``).
TYPE_SECRETS = {"none": (), "basic": ("password",), "login": ("password",),
                "google_service_account": ("service_account_key",)}
TYPE_SECRET_NAMES = tuple(sorted({n for names in TYPE_SECRETS.values() for n in names}))

# How the account form shows each setting (the REST endpoint sends this with the
# accounts, so the page and the endpoint cannot disagree about a setting's name,
# kind, limit or whether it is required). ``kind``: text, url (https), header_name,
# textarea, pairs (a JSON array of name/value objects). Wording follows
# README/restcollector_accounts.conf.spec.
AUTH_TYPE_LABELS = {
    "none": ("None", "No authentication. The account may still hold named secrets (an API "
                     "key, for example), which a collector's templates read as ${secret:<name>}."),
    "basic": ("Basic", "Sends Authorization: Basic with the user name and the password."),
    "login": ("Sign-in", "Signs in once per run at the sign-in URL, then sends the token with "
                         "each request. ${token} is then also available in a collector's URL, "
                         "parameters, headers and body. A 401 answer causes one sign-in again "
                         "and one retry."),
    "google_service_account": (
        "Google service account",
        "Signs a JWT with the service account's key and exchanges it at Google's token endpoint "
        "once per run (and again before the token expires), then sends Authorization: Bearer "
        "with each request. ${token} is then also available in a collector's URL, parameters, "
        "headers and body. A 401 answer causes one new token and one retry."),
}
ACCOUNT_FIELDS = {
    "username": {"label": "Username", "kind": "text", "max_length": MAX_USERNAME_LENGTH,
                 "help": "Required. The user name sent with the password. For Basic it must not "
                         "hold a colon."},
    "login_url": {"label": "Sign-in URL", "kind": "url", "max_length": core.MAX_URL_LENGTH,
                  "help": "Required. The https:// URL the sign-in request is sent to (POST). It "
                          "takes no ${...} placeholders."},
    "login_body": {"label": "Sign-in body", "kind": "textarea", "max_length": core.MAX_BODY_LENGTH,
                   "default": DEFAULT_LOGIN_BODY,
                   "help": "The sign-in request body. ${username}, ${password} and "
                           "${secret:<name>} are replaced. A body starting with { or [ is sent "
                           "as JSON (put |json on each value inside a string), any other as "
                           "application/x-www-form-urlencoded. Blank uses the default."},
    "token_from_header": {"label": "Token from header", "kind": "header_name",
                          "max_length": core.MAX_NAME_LENGTH,
                          "help": "The sign-in response header that holds the token. Set this or "
                                  "Token attribute; with neither, the whole response body "
                                  "(trimmed) is the token."},
    "token_attribute": {"label": "Token attribute", "kind": "text",
                        "max_length": core.MAX_DATA_FIELD_LENGTH,
                        "help": "The dotted path of the token in a JSON sign-in response, for "
                                "example data.token. Set this or Token from header."},
    "auth_header": {"label": "Header that carries the token", "kind": "header_name",
                    "max_length": core.MAX_NAME_LENGTH, "default": DEFAULT_AUTH_HEADER,
                    "help": "The request header each collector request carries the token in. "
                            "Blank uses Authorization."},
    "authorize_expression": {"label": "Header value", "kind": "text",
                             "max_length": core.MAX_VALUE_LENGTH, "default": DEFAULT_AUTHORIZE,
                             "help": "The value of that header. It must contain ${token}, where "
                                     "the token goes. Blank uses Bearer ${token}."},
    "scopes": {"label": "Scopes", "kind": "text", "max_length": MAX_SCOPES_LENGTH,
               "help": "Required. The OAuth scopes the token is for, separated by spaces or "
                       "commas, for example "
                       "https://www.googleapis.com/auth/admin.directory.user.readonly."},
    "subject": {"label": "Subject", "kind": "text", "max_length": MAX_SUBJECT_LENGTH,
                "help": "Optional. The email address of the user the service account acts as "
                        "(domain-wide delegation). Blank: the service account itself."},
    "auth_request_headers": {"label": "Sign-in request headers", "kind": "pairs",
                             "max_length": core.MAX_BODY_LENGTH,
                             "help": 'Headers sent with the sign-in request only: a JSON array of '
                                     '{"name": "...", "value": "..."} objects, up to 50. '
                                     '${username}, ${password} and ${secret:<name>} are replaced '
                                     'in values.'},
}
REQUIRED_SETTINGS = {"none": (), "basic": ("username",), "login": ("username", "login_url"),
                     "google_service_account": ("scopes",)}
SECRET_FIELDS = {
    "service_account_key": {
        "label": "Service account key (JSON)", "kind": "json_key",
        "help": "The whole JSON key file of the service account, from the Google Cloud console. "
                "Stored in Splunk's secret store and never shown again. Leave it blank when "
                "editing to keep the stored one."},
    "password": {"label": "Password",
                 "help": "Stored in Splunk's secret store and never shown again. Leave it blank "
                         "when editing to keep the stored one."},
}
# Whether a type needs its secret (see ``required_secrets``): a sign-in account needs it only
# when its body or headers use ${password}, which the default body does.
SECRET_REQUIRED = {"basic": ("password",), "google_service_account": ("service_account_key",)}

LOGIN_ROOTS = ("username", "password", "secret")
AUTHORIZE_ROOTS = ("token", "secret")


# ---------------------------------------------------------------- errors

class AuthError(Exception):
    """Signing in failed. ``safe_text`` is safe to log and to show."""

    def __init__(self, safe_text):
        Exception.__init__(self, safe_text)
        self.safe_text = safe_text


class AuthRejected(AuthError):
    def __init__(self):
        AuthError.__init__(self, "the server answered HTTP 401 again after signing in again; "
                                 "check the credentials")


class SecretMissing(AuthError):
    def __init__(self, account, name):
        # Both names are checked text ([A-Za-z0-9_-] and a secret name): they say
        # what to set and are not themselves secret.
        what = "no password stored" if name == "password" else "no secret %s" % name
        AuthError.__init__(self, "the account %s has %s; set it on the account (see the "
                                 "README's Accounts)" % (account, what))
        self.account = account
        self.name = name


class SecretStoreError(AuthError):
    def __init__(self, status, account=""):
        AuthError.__init__(
            self, "the secrets %scould not be read from storage/passwords%s"
            % ("of the account %s " % account if account else "", " (HTTP %d)" % status if status else ""))
        self.status = status


class AccountMissing(AuthError):
    def __init__(self, account):
        AuthError.__init__(self, "the account %s does not exist; create it or change the "
                                 "collector's account" % account)
        self.account = account


class AccountStoreError(AuthError):
    def __init__(self, status, account=""):
        AuthError.__init__(self, "the account %scould not be read%s"
                           % (account + " " if account else "", " (HTTP %d)" % status if status else ""))
        self.status = status


# --------------------------------------------------------------- redaction

class Redactor(object):
    """Masks registered values in text. ``add`` takes a value and registers
    the forms it can take in a URL, in JSON and as a Basic credential."""

    def __init__(self):
        self._values = set()
        self._pattern = None

    def clear(self):
        self._values = set()
        self._pattern = None

    def add(self, value):
        if not isinstance(value, str) or len(value) < MIN_REDACT_LENGTH:
            return
        forms = {
            value,
            urllib.parse.quote(value, safe=""),
            urllib.parse.quote_plus(value),
            json.dumps(value)[1:-1],
            json.dumps(value, ensure_ascii=False)[1:-1],
        }
        forms = {form for form in forms if len(form) >= MIN_REDACT_LENGTH}
        if forms <= self._values:
            return
        self._values |= forms
        # Longest first, so a header value is masked whole rather than leaving
        # the scheme word of "Bearer <token>" half-masked.
        self._pattern = re.compile("|".join(
            re.escape(form) for form in sorted(self._values, key=len, reverse=True)))

    @property
    def active(self):
        return self._pattern is not None

    def redact(self, text):
        if self._pattern is None or not isinstance(text, str):
            return text
        return self._pattern.sub(MASK, text)


class RedactingFilter(logging.Filter):
    """The second layer: the code logs fixed text, and this masks anything
    that slipped through (a message built from a secret) in every record."""

    def __init__(self, redactor):
        logging.Filter.__init__(self)
        self.redactor = redactor

    def filter(self, record):
        if self.redactor.active:
            record.msg = self.redactor.redact(record.getMessage())
            record.args = None
            # A traceback would be formatted later, from the exception.
            record.exc_info = None
            record.exc_text = None
        return True


# --------------------------------------------------------------- settings

AuthSettings = namedtuple("AuthSettings", [
    "type", "username", "login_url", "body_template", "login_headers",
    "token_from_header", "token_attribute", "auth_header", "authorize_template",
    "uses_password", "scopes", "subject",
], defaults=((), ""))
NO_AUTH = AuthSettings("none", "", "", None, [], "", "", DEFAULT_AUTH_HEADER, None, False)


check_account_name = core.check_account_name


def account_realm(account):
    """The storage/passwords realm of an account's secrets."""
    return REALM_PREFIX + account


def entity_name(realm, name):
    """storage/passwords entity id: ``realm:name:`` with ``:`` and ``\\`` in a
    part escaped, so a collector name holding a colon addresses only itself."""
    def escape(part):
        return part.replace("\\", "\\\\").replace(":", "\\:")
    return "%s:%s:" % (escape(realm), escape(name))


def basic_header(username, password):
    token = base64.b64encode(("%s:%s" % (username, password)).encode("utf-8")).decode("ascii")
    return "Basic " + token


def _storable(value, name):
    """Refuse text that cannot be stored or sent: a NUL, or an unpaired
    surrogate (JSON accepts ``"\\ud800"``) that fails later at encode time."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise core.SettingError(name, "holds a character that cannot be stored (an unpaired "
                                      "surrogate); remove it") from None
    if "\x00" in value:
        raise core.SettingError(name, "must not contain a NUL character")
    return value


def _text(raw, name):
    value = raw.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise core.SettingError(name, "must be text")
    return _storable(value, name).strip()


def _header_name(raw, name, default=""):
    value = _text(raw, name) or default
    if value and (len(value) > core.MAX_NAME_LENGTH or not core.HEADER_NAME.match(value)):
        raise core.SettingError(name, "must be a valid header name")
    return value


def _refuse_header_clash(settings, auth_header):
    if any(name.lower() == auth_header.lower() for name, _ in settings.headers):
        raise core.SettingError("collect_headers", "the %s header is set by authentication; "
                                                   "remove it from the headers" % auth_header)


def account_type(raw):
    """The ``authentication`` type of an account's raw settings."""
    kind = _text(raw, "authentication").lower() or "none"
    if kind not in core.AUTH_TYPES:
        raise core.SettingError("authentication", "must be one of %s" % ", ".join(core.AUTH_TYPES))
    return kind


def check_against_collector(auth, settings):
    """What an account and a collector must agree on: the header the account
    sets for the collector's requests must not also be one of its headers,
    because a second one would be replaced without a word.

    ``settings`` is the collector's ``core.parse_settings`` result."""
    if auth.type != "none":
        _refuse_header_clash(settings, auth.auth_header)


def parse_account(raw):
    """Validate the authentication settings of one account.

    ``raw`` holds ``authentication`` (blank: none) and that type's settings;
    settings of a type that is not chosen are ignored. Raises
    ``core.SettingError`` naming the setting, never its value.
    """
    kind = account_type(raw)
    if kind == "none":
        return NO_AUTH
    if kind == "google_service_account":
        return NO_AUTH._replace(type=kind, scopes=parse_scopes(raw.get("scopes")),
                                subject=parse_subject(raw.get("subject")),
                                authorize_template=core.compile_template(
                                    DEFAULT_AUTHORIZE, "authorize_expression",
                                    roots=AUTHORIZE_ROOTS, no_state=core.SIGN_IN_NO_STATE))
    username = _text(raw, "username")
    if not username:
        raise core.SettingError("username", "is required when authentication is %s" % kind)
    if len(username) > MAX_USERNAME_LENGTH:
        raise core.SettingError("username", "must be at most %d characters" % MAX_USERNAME_LENGTH)
    if any(ord(c) < 32 or ord(c) == 127 for c in username):
        raise core.SettingError("username", "must not contain control characters")
    if kind == "basic":
        if ":" in username:
            raise core.SettingError("username", "must not contain a colon when authentication "
                                                "is basic (it separates the user name from the password)")
        return NO_AUTH._replace(type="basic", username=username, uses_password=True)

    # login
    login_url = _text(raw, "login_url")
    if "${" in login_url:
        raise core.SettingError("login_url", "position %d: takes no placeholders; type the "
                                             "sign-in URL out" % (login_url.index("${") + 1))
    core.check_https_url(login_url, "login_url")

    body_text = raw.get("login_body")
    if body_text is None or (isinstance(body_text, str) and not body_text.strip()):
        body_text = DEFAULT_LOGIN_BODY
    if not isinstance(body_text, str):
        raise core.SettingError("login_body", "must be text")
    if len(body_text) > core.MAX_BODY_LENGTH:
        raise core.SettingError("login_body", "must be at most %d characters" % core.MAX_BODY_LENGTH)
    _storable(body_text, "login_body")
    body_template = core.compile_template(body_text, "login_body", roots=LOGIN_ROOTS, no_state=core.SIGN_IN_NO_STATE)

    headers = core.parse_pairs(_text(raw, "auth_request_headers"), "auth_request_headers",
                               LOGIN_ROOTS)
    uses_password = "password" in body_template.roots
    for _, value in headers:
        uses_password = uses_password or "password" in core.compile_template(
            value, "auth_request_headers", roots=LOGIN_ROOTS, no_state=core.SIGN_IN_NO_STATE).roots

    from_header = _header_name(raw, "token_from_header")
    attribute = _text(raw, "token_attribute")
    if from_header and attribute:
        raise core.SettingError("token_attribute", "cannot be set together with token_from_header; "
                                                   "set one of them, or neither to use the whole "
                                                   "sign-in response as the token")
    if attribute:
        if len(attribute) > core.MAX_DATA_FIELD_LENGTH or any(
                not part or any(ord(c) < 32 or ord(c) == 127 for c in part)
                for part in attribute.split(".")):
            raise core.SettingError("token_attribute", "must be a dotted path such as data.token "
                                                       "with no empty part")
    auth_header = _header_name(raw, "auth_header", DEFAULT_AUTH_HEADER)
    if auth_header.lower() in HOP_BY_HOP:
        raise core.SettingError("auth_header", "is set by the request itself and cannot carry "
                                               "the token")
    authorize = _text(raw, "authorize_expression") or DEFAULT_AUTHORIZE
    if len(authorize) > core.MAX_VALUE_LENGTH:
        raise core.SettingError("authorize_expression", "must be at most %d characters"
                                % core.MAX_VALUE_LENGTH)
    authorize_template = core.compile_template(authorize, "authorize_expression",
                                               roots=AUTHORIZE_ROOTS,
                                               no_state=core.SIGN_IN_NO_STATE)
    if "token" not in authorize_template.roots:
        raise core.SettingError("authorize_expression", "must contain ${token}, where the token "
                                                        "goes")
    result = AuthSettings("login", username, login_url, body_template, headers, from_header,
                          attribute, auth_header, authorize_template, uses_password)
    check_with_samples(result)
    return result


def required_secrets(auth):
    """The type secrets an account must hold for its settings to work: the
    password of a basic account, and of a login one that uses ``${password}``."""
    if auth.type == "basic" or (auth.type == "login" and auth.uses_password):
        return ("password",)
    if auth.type == "google_service_account":
        return ("service_account_key",)
    return ()


def check_with_samples(auth):
    """Build the sign-in request and the token header once with sample values,
    as ``core.check_with_samples`` does for the collect request, so a template
    that parses but can only fail at sign-in (``${'abc'|iso8601}`` in
    login_body) is refused when the collector is saved, with the message the
    run would have logged. The user name is the saved one; the password, every
    secret and the token are ``core.SAMPLE_VALUE``, and no secret is read."""
    def sample(_name):
        return core.SAMPLE_VALUE

    if auth.type == "google_service_account":
        # Nothing here is templated by the admin: the header is Bearer ${token}.
        return
    build_login_request(auth, core.SAMPLE_VALUE, sample)
    authorization_value(auth, core.SAMPLE_VALUE, sample)


# ------------------------------------------------------------------ login

def build_login_request(auth, password, resolver):
    """The sign-in POST. ``resolver`` serves ``${secret:...}``."""
    context = {"username": auth.username, "password": password, "secret": resolver}
    body = core.render_template(auth.body_template, context, "login_body")
    if len(body) > core.MAX_BODY_LENGTH:
        raise core.SettingError("login_body", "must be at most %d characters after replacement"
                                % core.MAX_BODY_LENGTH)
    headers = []
    for number, (name, value) in enumerate(auth.login_headers, 1):
        where = "entry %d" % number
        value_template = core.compile_template(value, "auth_request_headers", roots=LOGIN_ROOTS, no_state=core.SIGN_IN_NO_STATE)
        text = core._header_value(
            core.render_template(value_template, context, "auth_request_headers", where + ": the value"),
            where, "auth_request_headers")
        if text == "" and value_template.has_placeholders:
            continue
        headers.append((name, text))
    present = {name.lower() for name, _ in headers}
    if "content-type" not in present:
        headers.append(("Content-Type", "application/json" if body.lstrip()[:1] in ("{", "[")
                        else "application/x-www-form-urlencoded"))
    if "user-agent" not in present:
        headers.append(("User-Agent", core.USER_AGENT))
    if "accept" not in present:
        headers.append(("Accept", core.DEFAULT_ACCEPT))
    return core.PreparedRequest("POST", auth.login_url, headers, body.encode("utf-8"))


def authorization_value(auth, token, resolver):
    """The value of the header that carries the token (authorize_expression)."""
    text = core.render_template(auth.authorize_template, {"token": token, "secret": resolver},
                                "authorize_expression")
    return core._header_value(text, "the header value", "authorize_expression")


def _checked_token(token):
    if not token:
        raise AuthError("the sign-in response holds an empty token")
    if len(token) > MAX_TOKEN_LENGTH:
        raise AuthError("the token is longer than %d characters" % MAX_TOKEN_LENGTH)
    if any(ord(c) > 126 or ord(c) < 32 for c in token):
        raise AuthError("the token holds a character a header cannot carry")
    return token


def extract_token(auth, response):
    """The token from a sign-in response: a header, a JSON attribute, or the
    whole body as trimmed text."""
    if auth.token_from_header:
        wanted = auth.token_from_header.lower()
        for name, value in response.headers or ():
            if name.lower() == wanted:
                return _checked_token(str(value).strip())
        raise AuthError("token_from_header: the sign-in response has no such header")
    try:
        text = response.body.decode(core._charset(response.content_type))
    except (UnicodeDecodeError, LookupError):
        raise AuthError("the sign-in response is not valid text")
    if not auth.token_attribute:
        return _checked_token(text.strip())
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise AuthError("token_attribute: the sign-in response is not JSON")
    value = template.lookup(data, auth.token_attribute.split("."))
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise AuthError("token_attribute: not found in the sign-in response, or not text")
    return _checked_token(template.to_text(value).strip())



# ------------------------------------------------- Google service account

# The only hosts a signed JWT may be sent to. A key file is text an admin
# pastes (or that someone edits in storage/passwords later): without the pin an
# edited ``token_uri`` would send a JWT, which Google accepts for up to an
# hour, to a host the admin never meant to trust.
ALLOWED_TOKEN_HOSTS = ("oauth2.googleapis.com", "accounts.google.com")
JWT_LIFETIME = 3600
# Renew when less than this is left of a token's lifetime (or of half of it,
# for a short-lived token), so a long run never sends an expired one.
RENEW_MARGIN = 300
MIN_RSA_BITS = 2048
# A larger key would not fit a stored secret (MAX_SECRET_CHARS) and bounds the
# time one signature takes.
MAX_RSA_BITS = 4096
MAX_KEY_FILE_CHARS = 8192
RSA_OID = bytes.fromhex("2a864886f70d010101")
# DER prefix of DigestInfo for SHA-256 (RFC 8017, section 9.2 note 1).
SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]+\Z")
SUBJECT_PATTERN = re.compile(r"[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+\.[^@\s\x00-\x1f\x7f]+\Z")
KEY_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
EMAIL_PATTERN = SUBJECT_PATTERN
OAUTH_ERRORS = {
    "invalid_grant": "check that the key is current and not deleted, that this server's clock is "
                     "right, and, with subject, that domain-wide delegation is granted to the "
                     "service account",
    "invalid_client": "check that the service account exists and is enabled",
    "unauthorized_client": "the service account may not impersonate subject or was not granted "
                           "these scopes (domain-wide delegation)",
    "invalid_scope": "check scopes",
    "invalid_request": "check the key file and scopes",
    "unsupported_grant_type": "the token endpoint did not accept the request type; check the key "
                              "file's token_uri",
    "access_denied": "the service account is not allowed to get this token",
}
KEY_UNUSABLE = ("private_key is not a usable RSA private key (2048 to 4096 bits, PEM)")
TOKEN_URI_RULE = ("token_uri must be https://oauth2.googleapis.com/... or "
                  "https://accounts.google.com/...; other hosts are refused")

ServiceAccountKey = namedtuple("ServiceAccountKey", ["client_email", "token_uri", "key_id", "rsa"])
RsaKey = namedtuple("RsaKey", ["n", "e", "d", "bits"])


def parse_scopes(raw):
    """The scopes of an account, in order, each once. Raises
    ``core.SettingError`` naming ``scopes`` (never a value)."""
    if raw is not None and not isinstance(raw, str):
        raise core.SettingError("scopes", "must be text")
    if raw and len(raw) > MAX_SCOPES_LENGTH * 4:
        raise core.SettingError("scopes", "must be at most %d characters" % MAX_SCOPES_LENGTH)
    text = _text({"scopes": raw}, "scopes") if raw is not None else ""
    words = re.split(r"[ \t\r\n,]+", text.strip(" \t\r\n,"))
    words = [w for w in words if w]
    if not words:
        raise core.SettingError("scopes", "is required when authentication is "
                                          "google_service_account")
    scopes = []
    for word in words:
        if not SCOPE_TOKEN.match(word) or '"' in word or "\\" in word:
            raise core.SettingError("scopes", "holds a scope with a character an OAuth scope "
                                              "cannot have (no quote, backslash, space or "
                                              "control character); separate scopes with spaces "
                                              "or commas")
        if word not in scopes:
            scopes.append(word)
    if len(scopes) > MAX_SCOPES:
        raise core.SettingError("scopes", "holds %d scopes; at most %d are accepted"
                                % (len(scopes), MAX_SCOPES))
    if len(" ".join(scopes)) > MAX_SCOPES_LENGTH:
        raise core.SettingError("scopes", "must be at most %d characters" % MAX_SCOPES_LENGTH)
    return tuple(scopes)


def parse_subject(raw):
    """The email address the service account acts as, or ``""``."""
    if raw is not None and not isinstance(raw, str):
        raise core.SettingError("subject", "must be text")
    text = _text({"subject": raw}, "subject") if raw is not None else ""
    if not text:
        return ""
    if len(text) > MAX_SUBJECT_LENGTH or not SUBJECT_PATTERN.match(text):
        raise core.SettingError("subject", "must be one email address, such as "
                                           "admin@example.com")
    return text


def _fail_key():
    return core.SettingError("service_account_key", KEY_UNUSABLE)


def _der(data, start, end):
    """One DER element at ``start`` inside ``data[:end]``: ``(tag, body_start,
    body_end)``. Definite, minimal lengths only; raises ``ValueError`` on
    anything else (every read is bounds-checked, nothing is trusted)."""
    if start + 2 > end:
        raise ValueError("short")
    tag = data[start]
    length = data[start + 1]
    pos = start + 2
    if length & 0x80:
        count = length & 0x7f
        if count == 0 or count > 4 or pos + count > end:
            raise ValueError("length")
        length = int.from_bytes(data[pos:pos + count], "big")
        if length < 0x80 or data[pos] == 0:
            raise ValueError("not minimal")
        pos += count
    if pos + length > end:
        raise ValueError("overrun")
    return tag, pos, pos + length


def _children(data, element):
    """The elements inside a SEQUENCE, as ``(tag, body_start, body_end)``."""
    tag, pos, stop = element
    if tag != 0x30:
        raise ValueError("shape")
    children = []
    while pos < stop:
        child = _der(data, pos, stop)
        children.append(child)
        pos = child[2]
    return children


def _whole(data):
    """The one element that is all of ``data`` (nothing after it)."""
    element = _der(data, 0, len(data))
    if element[2] != len(data):
        raise ValueError("trailing bytes")
    return element


def _der_int(data, element):
    tag, start, stop = element
    if tag != 0x02 or stop <= start:
        raise ValueError("integer")
    raw = data[start:stop]
    if raw[0] & 0x80:
        raise ValueError("negative")
    return int.from_bytes(raw, "big")


def _rsa_from_der(der):
    """The ``RsaKey`` of a PKCS#8 (or bare PKCS#1) private key, strictly parsed
    and checked for consistency. Raises ``ValueError``."""
    top = _children(der, _whole(der))
    if len(top) == 3 and top[1][0] == 0x30:
        # PKCS#8: version 0, AlgorithmIdentifier (rsaEncryption, NULL), OCTET STRING.
        if _der_int(der, top[0]) != 0 or top[2][0] != 0x04:
            raise ValueError("version")
        algorithm = _children(der, top[1])
        if len(algorithm) not in (1, 2) or algorithm[0][0] != 0x06 \
                or der[algorithm[0][1]:algorithm[0][2]] != RSA_OID:
            raise ValueError("not RSA")
        if len(algorithm) == 2 and (algorithm[1][0] != 0x05 or algorithm[1][1] != algorithm[1][2]):
            raise ValueError("parameters")
        return _rsa_from_pkcs1(der[top[2][1]:top[2][2]])
    return _rsa_from_pkcs1(der)


def _rsa_from_pkcs1(der):
    top = _children(der, _whole(der))
    if len(top) != 9:
        raise ValueError("fields")
    values = [_der_int(der, element) for element in top]
    version, n, e, d, p, q = values[:6]
    if version != 0:
        raise ValueError("version")
    bits = n.bit_length()
    if not MIN_RSA_BITS <= bits <= MAX_RSA_BITS:
        raise ValueError("size")
    if e < 3 or e % 2 == 0 or e >= n or d < 2 or d >= n or p < 2 or q < 2:
        raise ValueError("values")
    if p * q != n:
        raise ValueError("inconsistent")
    # d must undo e: a key whose parts do not fit together would sign nonsense.
    if pow(pow(2, e, n), d, n) != 2:
        raise ValueError("inconsistent")
    return RsaKey(n, e, d, bits)


def _rsa_from_pem(text):
    """The ``RsaKey`` of a PEM private key (PKCS#8 or PKCS#1 labelled).
    Raises ``core.SettingError`` with fixed text: nothing of the key."""
    try:
        match = re.fullmatch(r"\s*-----BEGIN ([A-Z ]+)-----([^-]*)-----END ([A-Z ]+)-----\s*", text)
        if not match or match.group(1) != match.group(3) or match.group(1) not in (
                "PRIVATE KEY", "RSA PRIVATE KEY"):
            raise ValueError("pem")
        body = "".join(match.group(2).split())
        der = base64.b64decode(body.encode("ascii"), validate=True)
        return _rsa_from_der(der)
    except (ValueError, UnicodeError, IndexError, OverflowError, RecursionError):
        raise _fail_key() from None


def _pem_lines(text):
    """The body lines of a PEM, for the redactor."""
    return [line.strip() for line in text.splitlines()
            if len(line.strip()) >= 16 and not line.strip().startswith("-----")]


def _token_uri(value):
    """A token URI that is https, on an allowed host and port 443, with no user
    information. Raises ``core.SettingError``."""
    try:
        core.check_https_url(value, "service_account_key")
        parts = urllib.parse.urlsplit(value)
        host = (parts.hostname or "").lower()
        port = parts.port
        if parts.username is not None or parts.password is not None:
            raise ValueError("userinfo")
    except (core.SettingError, ValueError):
        raise core.SettingError("service_account_key", TOKEN_URI_RULE) from None
    if host not in ALLOWED_TOKEN_HOSTS or port not in (None, 443) or "@" in parts.netloc:
        raise core.SettingError("service_account_key", TOKEN_URI_RULE)
    return value


def parse_service_account_key(text):
    """``(ServiceAccountKey, canonical_text)`` of a key file's content, or
    ``core.SettingError`` for ``service_account_key`` with fixed text that
    names what is wrong and never holds a byte of the key.

    The canonical text is the whole file as compact ASCII JSON, so nothing is
    lost and no raw newline or non-ASCII character can trip the secret store."""
    if not isinstance(text, str):
        raise core.SettingError("service_account_key", "must be text")
    if len(text) > MAX_KEY_FILE_CHARS:
        raise core.SettingError("service_account_key", "is over %d characters; paste the key "
                                                       "file of one service account"
                                % MAX_KEY_FILE_CHARS)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise core.SettingError("service_account_key", "is not valid JSON; paste the whole key "
                                                       "file") from None
    if "\x00" in text:
        raise core.SettingError("service_account_key", "is not valid JSON; paste the whole key "
                                                       "file")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise core.SettingError("service_account_key", "is not valid JSON; paste the whole key "
                                                       "file") from None
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise core.SettingError("service_account_key", 'is not a service account key file (its '
                                                       '"type" must be "service_account")')
    missing = [name for name in ("client_email", "private_key", "token_uri")
               if not isinstance(data.get(name), str) or not data.get(name).strip()]
    if missing:
        raise core.SettingError("service_account_key", "the key file has no %s" % ", ".join(missing))
    email = data["client_email"].strip()
    if len(email) > MAX_SUBJECT_LENGTH or not email.isascii() or not EMAIL_PATTERN.match(email):
        raise core.SettingError("service_account_key", "client_email is not an email address")
    token_uri = _token_uri(data["token_uri"].strip())
    rsa = _rsa_from_pem(data["private_key"])
    key_id = data.get("private_key_id")
    key_id = key_id if isinstance(key_id, str) and KEY_ID_PATTERN.match(key_id) else ""
    try:
        canonical = json.dumps(data, separators=(",", ":"), ensure_ascii=True)
    except (ValueError, RecursionError):
        raise core.SettingError("service_account_key", "is not valid JSON; paste the whole key "
                                                       "file") from None
    if len(canonical) > MAX_KEY_FILE_CHARS:
        raise core.SettingError("service_account_key", "is over %d characters; paste the key "
                                                       "file of one service account"
                                % MAX_KEY_FILE_CHARS)
    return ServiceAccountKey(email, token_uri, key_id, rsa), canonical


def rs256_sign(rsa, data):
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017) over ``data``: the signature
    of a JWT's ``<header>.<claims>``.

    Two safeguards a hand-written signer needs: the private operation is
    blinded (a random factor, so how long it takes does not depend on the key),
    and the result is verified with the public exponent before it is returned,
    so a fault yields an error rather than a signature that leaks a prime."""
    size = (rsa.bits + 7) // 8
    digest = SHA256_DIGEST_INFO + hashlib.sha256(data).digest()
    padding = size - len(digest) - 3
    message = int.from_bytes(b"\x00\x01" + b"\xff" * padding + b"\x00" + digest, "big")
    while True:
        blind = secrets.randbelow(rsa.n - 2) + 2
        if math.gcd(blind, rsa.n) == 1:
            break
    blinded = message * pow(blind, rsa.e, rsa.n) % rsa.n
    signature = pow(blinded, rsa.d, rsa.n) * pow(blind, -1, rsa.n) % rsa.n
    if pow(signature, rsa.e, rsa.n) != message:
        raise AuthError("the token request could not be signed; check the service account key")
    return signature.to_bytes(size, "big")


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def build_assertion(key, scopes, subject, now):
    """The signed JWT. Returns ``(jwt, signature_segment)``."""
    issued = int(now)
    header = {"alg": "RS256", "typ": "JWT"}
    if key.key_id:
        header["kid"] = key.key_id
    claims = {"iss": key.client_email, "scope": " ".join(scopes), "aud": key.token_uri,
              "iat": issued, "exp": issued + JWT_LIFETIME}
    if subject:
        claims["sub"] = subject
    signing_input = "%s.%s" % (
        _b64url(json.dumps(header, separators=(",", ":")).encode("ascii")),
        _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8")))
    signature = _b64url(rs256_sign(key.rsa, signing_input.encode("ascii")))
    return "%s.%s" % (signing_input, signature), signature


def token_request(key, assertion):
    body = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
    headers = [("Content-Type", "application/x-www-form-urlencoded"),
               ("User-Agent", core.USER_AGENT), ("Accept", "application/json")]
    return core.PreparedRequest("POST", key.token_uri, headers, body.encode("ascii"))


def parse_token_response(response):
    """``(token, lifetime_seconds | None)`` of a token answer. Raises ``AuthError``."""
    try:
        data = json.loads(response.body.decode("utf-8"))
    except (ValueError, RecursionError, UnicodeError):
        raise AuthError("the token response is not JSON")
    if not isinstance(data, dict):
        raise AuthError("the token response is not a JSON object")
    token = data.get("access_token")
    if not isinstance(token, str):
        raise AuthError("the token response has no access_token")
    kind = data.get("token_type")
    if kind is not None and (not isinstance(kind, str) or kind.lower() != "bearer"):
        raise AuthError("the token response is not a Bearer token")
    token = _checked_token(token)
    lifetime = data.get("expires_in")
    if isinstance(lifetime, str) and lifetime.isascii() and lifetime.isdigit() and len(lifetime) <= 6:
        lifetime = int(lifetime)
    if isinstance(lifetime, bool) or not isinstance(lifetime, int) or not 1 <= lifetime <= 86400:
        lifetime = None
    return token, lifetime


def token_refusal(exc):
    """The run's message for a refused token request: the status and, when the
    answer's OAuth ``error`` is one of a fixed list, what to check. The code is
    only compared with the list; ``error_description`` is never read."""
    code = ""
    try:
        data = json.loads(exc.body[:MAX_TOKEN_ERROR_BYTES].decode("utf-8")) if exc.body else None
        if isinstance(data, dict) and isinstance(data.get("error"), str):
            code = data["error"]
    except (ValueError, RecursionError, UnicodeError):
        code = ""
    if exc.status in (400, 401) and code in OAUTH_ERRORS:
        return ("the token request was refused (HTTP %d, %s); %s%s"
                % (exc.status, code, OAUTH_ERRORS[code], core.retry_suffix(exc)))
    return "the token request failed: the server answered HTTP %d%s" % (exc.status,
                                                                        core.retry_suffix(exc))


# ---------------------------------------------------------------- session

class AuthSession(object):
    """Authentication state for one run of one collector.

    ``account`` is the account's name ('' for a collector with none).
    ``read_secret(name)`` returns the account's stored secret or None and may
    raise ``SecretStoreError``. ``send(prepared, setting, cap)`` returns a
    response or raises what ``restcollector_http.fetch`` raises. Both are
    injected.
    """

    def __init__(self, auth, account, read_secret, send, redactor, clock=time.monotonic,
                 wall=time.time):
        self.auth = auth
        self.type = auth.type
        self.account = account
        self._read = read_secret
        self._send = send
        self._redactor = redactor
        self._secrets = {}
        self._token = ""
        self._header_value = ""
        self._clock = clock
        self._wall = wall
        self._renew_at = None

    # secrets ---------------------------------------------------------
    def resolver(self, name):
        """For ``${secret:<name>}``: read once per run, then cached."""
        if self.type == "google_service_account" and name == "service_account_key":
            # The key only signs the token request: a template that could read
            # it would send the private key to the API being collected.
            raise AuthError("the secret service_account_key of a Google service account signs "
                            "the token request only; it cannot be used in a template")
        return self._named(name)

    def _named(self, name):
        if name not in self._secrets:
            try:
                value = self._read(name)
            except SecretStoreError as exc:
                raise SecretStoreError(exc.status, self.account) from None
            if not isinstance(value, str):
                raise SecretMissing(self.account, name)
            self._redactor.add(value)
            self._secrets[name] = value
        return self._secrets[name]

    def _own_password(self):
        return self._named("password")

    # sign-in ---------------------------------------------------------
    def _register_key(self, text):
        """Everything of the key that must never be printed. ``add`` already
        covers the stored text; the PEM and each of its lines are what an error
        from a library would show."""
        try:
            pem = json.loads(text)["private_key"]
        except (ValueError, KeyError, TypeError, RecursionError):
            return
        if isinstance(pem, str):
            self._redactor.add(pem)
            self._redactor.add(pem.strip())
            lines = _pem_lines(pem)
            for line in lines:
                self._redactor.add(line)
            self._redactor.add("".join(lines))

    def _google_start(self):
        # Read from the store each time (a replaced key is picked up) and checked
        # again: the store can be edited after the account was saved.
        self._secrets.pop("service_account_key", None)
        text = self._named("service_account_key")
        self._register_key(text)
        try:
            key = parse_service_account_key(text)[0]
        except core.SettingError as exc:
            raise AuthError("the account %s holds a service account key that is not valid: %s"
                            % (self.account, exc.message)) from None
        assertion, signature = build_assertion(key, self.auth.scopes, self.auth.subject,
                                               self._wall())
        self._redactor.add(assertion)
        self._redactor.add(signature)
        request = token_request(key, assertion)
        # The JWT is in the request body only; its form-encoded copy is the
        # same characters (base64url and dots), so the redactor covers it.
        try:
            response = self._send(request, "token_uri", MAX_TOKEN_RESPONSE_BYTES,
                                  error_cap=MAX_TOKEN_ERROR_BYTES)
        except core.HTTPStatusError as exc:
            raise AuthError(token_refusal(exc))
        except core.ResponseTooLarge:
            raise AuthError("the token response is larger than 64 KiB")
        except core.RedirectRefused:
            raise AuthError("the token request was redirected, and a redirect of a token "
                            "request is not followed")
        except (core.SettingError, AuthError):
            raise
        except Exception as exc:  # noqa: BLE001 - mapped to fixed text, never str(exc)
            raise AuthError("the token request failed: " + core.describe_error(exc))
        token, lifetime = parse_token_response(response)
        self._token = token
        self._redactor.add(token)
        self._set_header(authorization_value(self.auth, token, self.resolver))
        # Renewed before it runs out; without expires_in the server gave no
        # lifetime, so none is assumed and a 401 renews it.
        if lifetime is None:
            self._renew_at = None
        else:
            self._renew_at = self._clock() + lifetime - min(RENEW_MARGIN, lifetime / 2.0)

    def renew_if_due(self):
        """Get a new token when the current one is about to expire."""
        if self.type == "google_service_account" and self._renew_at is not None \
                and self._clock() >= self._renew_at:
            self.start()

    def start(self):
        if self.type == "google_service_account":
            self._google_start()
        elif self.type == "basic":
            password = self._own_password()
            header = basic_header(self.auth.username, password)
            self._redactor.add("%s:%s" % (self.auth.username, password))
            # The bare base64 credential too: an API may echo it without "Basic ".
            self._redactor.add(header[len("Basic "):])
            self._set_header(header)
        elif self.type == "login":
            password = self._own_password() if self.auth.uses_password else ""
            request = build_login_request(self.auth, password, self.resolver)
            try:
                response = self._send(request, "login_url", MAX_LOGIN_RESPONSE_BYTES)
            except core.HTTPStatusError as exc:
                if exc.status in (401, 403) and self.auth.uses_password:
                    raise AuthError(
                        "the sign-in request was refused (HTTP %d); check the user name and the "
                        "password of the account %s%s" % (exc.status, self.account,
                                                          core.retry_suffix(exc)))
                if exc.status in (401, 403):
                    # The password is not part of this sign-in, so naming it
                    # would send the admin to the wrong place.
                    raise AuthError(
                        "the sign-in request was refused (HTTP %d); check login_body, "
                        "auth_request_headers and the secrets they use in the account %s%s"
                        % (exc.status, self.account, core.retry_suffix(exc)))
                raise AuthError("the sign-in request failed: the server answered HTTP %d%s"
                                % (exc.status, core.retry_suffix(exc)))
            except core.ResponseTooLarge:
                raise AuthError("the sign-in response is larger than 1 MiB")
            except core.RedirectRefused:
                raise AuthError("the sign-in request was redirected, and a redirect of a sign-in "
                                "is not followed")
            except (core.SettingError, AuthError):
                raise
            except Exception as exc:  # noqa: BLE001 - mapped to fixed text, never str(exc)
                raise AuthError("the sign-in request failed: " + core.describe_error(exc))
            self._token = extract_token(self.auth, response)
            self._redactor.add(self._token)
            self._set_header(authorization_value(self.auth, self._token, self.resolver))

    def _set_header(self, value):
        self._header_value = value
        self._redactor.add(value)

    def reauthenticate(self):
        """Sign in again. A basic credential is read again, so a password
        changed since the run began is picked up."""
        self._secrets.pop("password", None)
        self._secrets.pop("service_account_key", None)
        self.start()

    # use -------------------------------------------------------------
    def context(self):
        """The values ``${token}`` and ``${secret:...}`` render from."""
        return {"token": self._token, "secret": self.resolver}

    def apply(self, prepared):
        if self.type == "none" or not self._header_value:
            return prepared
        return prepared._replace(headers=list(prepared.headers)
                                 + [(self.auth.auth_header, self._header_value)])


def send_with_auth(session, build, send):
    """Send one request with the session's credentials.

    ``build(context)`` returns the request; it is called again after a
    re-authentication, so ``${token}`` is current. A 401 triggers one
    sign-in and one retry of the same request; a second 401 raises
    ``AuthRejected``. With no authentication a 401 is an ordinary error.
    """
    for attempt in (0, 1):
        session.renew_if_due()
        prepared = session.apply(build(session.context()))
        try:
            return send(prepared)
        except core.HTTPStatusError as exc:
            if exc.status != 401 or session.type == "none":
                raise
            if attempt:
                raise AuthRejected()
            session.reauthenticate()
