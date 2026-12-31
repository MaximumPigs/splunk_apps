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
``basic``, ``token``, ``login``, ``oauth``, ``google_service_account`` and
``hmac``, as the settings of an account.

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
  registered with the ``Redactor``, which masks it (and its URL-encoded, JSON and
  XML forms, its hex, and its base64 in either alphabet, padded or not) in each log
  record and each event.
* The Google key's private key, the signed JWT and the access token are
  registered with the ``Redactor`` before anything is sent, and the signer is
  this module's own standard-library code (no third-party library).
* A token or any other value that came from a response is only ever a value in
  a template's context. ``render`` never parses its output, so ``${...}``
  inside a token stays literal text.
"""

import base64
import bisect
import hashlib
import hmac
import html.entities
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
    "token": ("token_location", "auth_header", "authorize_expression"),
    "login": ("username", "login_url", "login_body", "token_from_header", "token_attribute",
              "auth_header", "authorize_expression", "auth_request_headers"),
    "oauth": ("login_url", "client_authentication", "client_id", "auth_request_params",
              "client_secret_param", "token_attribute", "auth_header", "authorize_expression",
              "auth_request_headers", "refresh_token_field", "rotate_refresh_token", "refresh_url",
              "refresh_grant_params"),
    "google_service_account": ("scopes", "subject"),
    "hmac": ("hmac_algorithm", "hmac_encoding", "hmac_key_encoding", "hmac_string_to_sign",
             "hmac_signature_header", "hmac_signature_expression", "hmac_timestamp_header",
             "hmac_nonce_header"),
}
ACCOUNT_SETTING_NAMES = tuple(sorted({n for names in ACCOUNT_SETTINGS.values() for n in names}))
# Which service account and key a stored key file is (its client_email and private_key_id).
# Neither is secret. The accounts endpoint writes them from the key file; they are not settings,
# so no request can name them and the form never draws them as fields.
KEY_IDENTITY_NAMES = ("service_account_email", "service_account_key_id")
# The secret each type keeps under its own name (reported as ``<name>_set``).
TYPE_SECRETS = {"none": (), "basic": ("password",), "token": ("api_token",), "login": ("password",),
                "oauth": ("client_secret", "refresh_token"),
                "google_service_account": ("service_account_key",), "hmac": ("hmac_key",)}
TYPE_SECRET_NAMES = tuple(sorted({n for names in TYPE_SECRETS.values() for n in names}))
# The type secrets an account works without, and so the only ones a save may delete.
OPTIONAL_SECRETS = {"oauth": ("refresh_token",)}

# How the account form shows each setting (the REST endpoint sends this with the
# accounts, so the page and the endpoint cannot disagree about a setting's name,
# kind, limit or whether it is required). ``kind``: text, url (https), header_name,
# textarea, pairs (a JSON array of name/value objects). Wording follows
# README/restcollector_accounts.conf.spec.
AUTH_TYPE_LABELS = {
    "none": ("None", "No authentication. The account may still hold named secrets (an API "
                     "key, for example), which a collector's templates read as ${secret:<name>}."),
    "basic": ("Basic", "Sends Authorization: Basic with the user name and the password."),
    "token": ("Token", "Sends a fixed API token with each request, in a header or in the request "
                       "body. ${token} is then also available in a collector's URL, parameters, "
                       "headers and body. A 401 answer causes the token to be read again and one "
                       "retry."),
    "login": ("Sign-in", "Signs in once per run at the sign-in URL, then sends the token with "
                         "each request. ${token} is then also available in a collector's URL, "
                         "parameters, headers and body. A 401 answer causes one sign-in again "
                         "and one retry."),
    "oauth": ("OAuth", "Gets an access token at the token URL once per run: with the stored refresh "
                       "token when the account holds one, else with the token request parameters "
                       "and the client secret. ${token} is then also available in a collector's "
                       "URL, parameters, headers and body. A 401 answer causes one refresh (or one "
                       "new token request) and one retry."),
    "google_service_account": (
        "Google service account",
        "Signs a JWT with the service account's key and exchanges it at Google's token endpoint "
        "once per run (and again before the token expires), then sends Authorization: Bearer "
        "with each request. ${token} is then also available in a collector's URL, parameters, "
        "headers and body. A 401 answer causes one new token and one retry."),
    "hmac": ("HMAC signature",
             "Signs each request with an HMAC of its method, path, query, body and a timestamp, "
             "keyed with the account's HMAC key, and sends the signature and the timestamp in "
             "headers. Every page and every retry is signed again. A 401 answer causes the key "
             "to be read again and one retry."),
}
ACCOUNT_FIELDS = {
    "username": {"label": "Username", "kind": "text", "max_length": MAX_USERNAME_LENGTH,
                 "help": "Required. The user name sent with the password."},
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
    "authorize_expression": {"label": "Header value", "kind": "text", "must_use": "token",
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
# The string to sign of an HMAC account, typed with \n for a line break: the layout the
# mock API's /auth/hmac route checks and most signed APIs use.
DEFAULT_STRING_TO_SIGN = "${method}\\n${path}\\n${query}\\n${timestamp}\\n${body_sha256}"
DEFAULT_SIGNATURE_HEADER = "X-Signature"
DEFAULT_SIGNATURE_EXPRESSION = "${signature}"
DEFAULT_TIMESTAMP_HEADER = "X-Timestamp"
# Algorithm and encoding words, each with the name the form shows.
HMAC_ALGORITHMS = (("sha256", "SHA-256"), ("sha512", "SHA-512"), ("sha1", "SHA-1"))
HMAC_ENCODINGS = (("hex", "Hex (lower case)"), ("base64", "Base64"))
# How the stored HMAC key is written: as text, or as an encoding of the bytes the API signs with.
HMAC_KEY_ENCODINGS = (("text", "Text (UTF-8)"), ("base64", "Base64"), ("hex", "Hex"))
# Padded base64 in the standard alphabet, matched from the start: what a base64 key must be, and
# how the Redactor knows a value that was encoded before it came to it.
_PADDED_BASE64 = re.compile(r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?\Z")
# The whole form of an encoded key, checked before it is decoded: the standard library alone is
# not strict, and not the same on every version (b64decode(validate=True) takes "QUI==" on 3.9
# and refuses it on 3.13; bytes.fromhex skips spaces).
HMAC_KEY_FORMS = {
    "base64": _PADDED_BASE64,
    "hex": re.compile(r"(?:[0-9A-Fa-f]{2})+\Z"),
}
HMAC_KEY_RULES = {
    "base64": "is not valid base64, which hmac_key_encoding says it is: copy the key again as the "
              "API issued it (letters, digits, + and /, with = padding; - and _ are not accepted), "
              "or choose another key encoding",
    "hex": "is not valid hex, which hmac_key_encoding says it is: use an even number of the "
           "characters 0-9 and a-f with nothing between them, or choose another key encoding",
}
HMAC_DIGESTS = {"sha256": hashlib.sha256, "sha512": hashlib.sha512, "sha1": hashlib.sha1}
# What a string to sign can read; the signature header's value reads the others.
HMAC_ROOTS = ("method", "path", "query", "body", "body_sha256", "timestamp", "nonce", "secret")
HMAC_VALUE_ROOTS = ("signature", "timestamp", "nonce", "secret")
HMAC_KEY_IN_TEMPLATE = ("the secret hmac_key of an HMAC account signs requests only; it cannot be "
                        "used in a template")
HMAC_REASONS = {"token": "uses ${token}, which an HMAC account does not have: nothing is signed "
                         "in at; the key signs each request"}
DEFAULT_TOKEN_PARAMS = '[{"name": "grant_type", "value": "client_credentials"}]'
DEFAULT_REFRESH_PARAMS = '[{"name": "grant_type", "value": "refresh_token"}]'
DEFAULT_CLIENT_SECRET_PARAM = "client_secret"
DEFAULT_ACCESS_TOKEN_FIELD = "access_token"
DEFAULT_REFRESH_TOKEN_FIELD = "refresh_token"
ACCOUNT_FIELDS.update({
    "auth_request_params": {
        "label": "Token request parameters", "kind": "pairs", "max_length": core.MAX_BODY_LENGTH,
        "help": 'Form fields sent with the token request: a JSON array of {"name": "...", '
                '"value": "..."} objects, up to 50. With form fields, put the client id here. '
                '${secret:<name>} is replaced in values. The client secret is added by the app. '
                'Blank sends grant_type=client_credentials.'},
    "client_secret_param": {
        "label": "Client secret field name", "kind": "text", "max_length": core.MAX_NAME_LENGTH,
        "default": DEFAULT_CLIENT_SECRET_PARAM,
        "when": {"client_authentication": ["post"]},
        "help": "The name of the form field the client secret is sent as, in the token request "
                "and in the refresh request. Blank uses client_secret."},
    "refresh_token_field": {
        "label": "Refresh token attribute", "kind": "text",
        "max_length": core.MAX_DATA_FIELD_LENGTH, "default": DEFAULT_REFRESH_TOKEN_FIELD,
        "help": "The dotted path of the refresh token in the JSON answer. Blank uses "
                "refresh_token."},
    "rotate_refresh_token": {
        "label": "Rotate refresh token", "kind": "flag", "max_length": 5,
        "help": "Tick it when the server issues a new refresh token with each refresh: every new "
                "one is saved to the account's secrets, so the next run starts from it. Off, "
                "nothing is ever written back."},
    "refresh_url": {
        "label": "Refresh URL", "kind": "url", "max_length": core.MAX_URL_LENGTH,
        "help": "Optional. The https:// URL a refresh is sent to (POST). Blank uses the token "
                "URL. It takes no ${...} placeholders."},
    "refresh_grant_params": {
        "label": "Refresh request parameters", "kind": "pairs", "max_length": core.MAX_BODY_LENGTH,
        "help": 'Form fields sent with the refresh request: a JSON array of {"name": "...", '
                '"value": "..."} objects, up to 50. The refresh token and the client secret are '
                'added by the app. Blank sends grant_type=refresh_token.'},
})
ACCOUNT_FIELDS.update({
    "hmac_algorithm": {
        "label": "Algorithm", "kind": "choice", "max_length": 6, "default": "sha256",
        "choices": [list(pair) for pair in HMAC_ALGORITHMS],
        "help": "The hash the signature is made with. Use SHA-256 unless the API says "
                "otherwise; SHA-1 is only for an API that requires it."},
    "hmac_encoding": {
        "label": "Signature encoding", "kind": "choice", "max_length": 6, "default": "hex",
        "choices": [list(pair) for pair in HMAC_ENCODINGS],
        "help": "How the signature's bytes are written: lower-case hexadecimal, or standard "
                "base64 with padding."},
    "hmac_key_encoding": {
        "label": "Key encoding", "kind": "choice", "max_length": 6, "default": "text",
        "choices": [list(pair) for pair in HMAC_KEY_ENCODINGS],
        "help": "How the HMAC key below is written. Text uses it as typed. Choose Base64 or Hex "
                "when the API's documentation says the key is decoded before signing. It does not "
                "change how the signature is written."},
    "hmac_string_to_sign": {
        "label": "String to sign", "kind": "text", "max_length": core.MAX_VALUE_LENGTH,
        "default": DEFAULT_STRING_TO_SIGN,
        "help": "The text that is signed. ${method}, ${path}, ${query} (parameters sorted by "
                "name, URL-encoded), ${body}, ${body_sha256} (hex), ${timestamp} (epoch "
                "seconds), ${nonce} (32 random hex characters, new for each request) and "
                "${secret:<name>} are replaced. Type \\n for a line break and \\\\ for a "
                "backslash. Blank uses the default."},
    "hmac_signature_header": {
        "label": "Signature header", "kind": "header_name", "max_length": core.MAX_NAME_LENGTH,
        "default": DEFAULT_SIGNATURE_HEADER,
        "help": "The request header the signature is sent in. Blank uses X-Signature."},
    "hmac_signature_expression": {
        "label": "Signature header value", "kind": "text", "max_length": core.MAX_VALUE_LENGTH,
        "default": DEFAULT_SIGNATURE_EXPRESSION,
        "help": "The value of that header. It must contain ${signature}; ${timestamp} and "
                "${nonce} are also available, for example HMAC ${signature}. Blank uses "
                "${signature}."},
    "hmac_timestamp_header": {
        "label": "Timestamp header", "kind": "header_name", "max_length": core.MAX_NAME_LENGTH,
        "default": DEFAULT_TIMESTAMP_HEADER,
        "help": "The request header the timestamp (epoch seconds) is sent in. Blank uses "
                "X-Timestamp."},
    "hmac_nonce_header": {
        "label": "Nonce header", "kind": "header_name", "max_length": core.MAX_NAME_LENGTH,
        "help": "Optional. The request header the nonce is sent in. Blank: no nonce header. "
                "Needed when the string to sign uses ${nonce}, unless ${nonce} is in the "
                "signature header value."},
})
# How an OAuth account sends its client id and client secret to the token server (RFC 6749,
# section 2.3.1). The words are the last part of the registered method names.
CLIENT_AUTHENTICATION = (("post", "Form fields (client_secret_post)"),
                         ("basic", "HTTP Basic header (client_secret_basic)"))
MAX_CLIENT_ID_LENGTH = 1024
ACCOUNT_FIELDS.update({
    "client_authentication": {
        "label": "Client authentication", "kind": "choice", "max_length": 5, "default": "post",
        "choices": [list(pair) for pair in CLIENT_AUTHENTICATION],
        "help": "How the client id and client secret are sent to the token server, in the token "
                "and refresh requests. Form fields: in the request body. HTTP Basic: in the "
                "Authorization header. Use what the API's documentation says; when it says "
                "nothing, start with form fields."},
    "client_id": {
        "label": "Client ID", "kind": "text", "max_length": MAX_CLIENT_ID_LENGTH,
        "when": {"client_authentication": ["basic"]},
        "help": "Required for HTTP Basic. The client id the API gave you. It is not secret. Type "
                "it here only, not in the request parameters."},
})
# Where a token account puts its token.
TOKEN_LOCATIONS = (("header", "Header"), ("body", "Body"))
ACCOUNT_FIELDS["token_location"] = {
    "label": "Where the token goes", "kind": "choice", "max_length": 6, "default": "header",
    "choices": [list(pair) for pair in TOKEN_LOCATIONS],
    "help": "Header: each request carries the token in a header. Body: no header is added; put "
            "${token} where the API wants it, in the collector's body, or in its parameters with "
            "the post method."}
# The header settings of a token account are only read, so only shown, for a header.
_IN_HEADER = {"token_location": ["header"]}

# What a type shows differently from the other types that share the field.
TYPE_FIELD_OVERRIDES = {"basic": {
    # Basic joins the user name and password with a colon, so save refuses one that holds a colon
    # (parse_account); a sign-in account sends it in a body and takes any, so only this form says so.
    "username": {"help": "Required. The user name sent with the password. It must not hold a "
                         "colon."},
}, "token": {
    "auth_header": {"when": _IN_HEADER,
                    "help": "The request header each collector request carries the token in, for "
                            "example X-API-Key. Blank uses Authorization."},
    "authorize_expression": {"when": _IN_HEADER,
                             "help": "The value of that header. It must contain ${token}, where "
                                     "the token goes; ${token} alone sends the bare token. Blank "
                                     "uses Bearer ${token}."},
}, "oauth": {
    "login_url": {"label": "Token URL",
                  "help": "Required. The https:// URL the token request is sent to (POST). It "
                          "takes no ${...} placeholders."},
    "token_attribute": {"default": DEFAULT_ACCESS_TOKEN_FIELD,
                        "help": "The dotted path of the access token in the JSON answer, for "
                                "example data.token. Blank uses access_token."},
    "auth_request_headers": {"label": "Token request headers",
                             "help": 'Headers sent with the token and refresh requests only: a '
                                     'JSON array of {"name": "...", "value": "..."} objects, up '
                                     'to 50. ${secret:<name>} is replaced in values.'},
}}


def field_for(kind, field):
    """The form's description of one setting of an account type: the shared one,
    with what that type words differently."""
    entry = dict(ACCOUNT_FIELDS[field])
    entry.update(TYPE_FIELD_OVERRIDES.get(kind, {}).get(field, {}))
    return entry


REQUIRED_SETTINGS = {"none": (), "basic": ("username",), "token": (),
                     "login": ("username", "login_url"),
                     # client_id is shown, and needed, only for HTTP Basic (its ``when``).
                     "oauth": ("login_url", "client_id"), "google_service_account": ("scopes",),
                     "hmac": ()}
SECRET_FIELDS = {
    "service_account_key": {
        "label": "Service account key (JSON)", "kind": "json_key",
        "help": "The whole JSON key file of the service account, from the Google Cloud console. "
                "Stored in Splunk's secret store and never shown again. Leave it blank when "
                "editing to keep the stored one."},
    "api_token": {
        "label": "API token",
        "help": "Stored in Splunk's secret store and never shown again. Spaces and line breaks "
                "around it are removed. Leave it blank when editing to keep the stored one."},
    "password": {"label": "Password",
                 "help": "Stored in Splunk's secret store and never shown again. Leave it blank "
                         "when editing to keep the stored one."},
    "client_secret": {
        "label": "Client secret",
        "help": "Stored in Splunk's secret store and never shown again. Leave it blank when "
                "editing to keep the stored one."},
    "hmac_key": {
        "label": "HMAC key",
        "help": "Stored in Splunk's secret store and never shown again. It is read as Key "
                "encoding says. Leave it blank when editing to keep the stored one."},
    "refresh_token": {
        "label": "Refresh token",
        "help": "Optional. A refresh token to start from. Stored in Splunk's secret store and "
                "never shown again. With Rotate refresh token on, each new one the server "
                "returns is saved here. Leave it blank when editing to keep the stored one, or use "
                "Delete to remove it, for example when the server has revoked it."},
}
# Whether a type needs its secret (see ``required_secrets``): a sign-in account needs it only
# when its body or headers use ${password}, which the default body does.
SECRET_REQUIRED = {"basic": ("password",), "token": ("api_token",), "oauth": ("client_secret",),
                   "google_service_account": ("service_account_key",), "hmac": ("hmac_key",)}

LOGIN_ROOTS = ("username", "password", "secret")
AUTHORIZE_ROOTS = ("token", "secret")
# An OAuth account's requests have no user name or password: only secrets.
OAUTH_ROOTS = ("secret",)
REFRESH_FIELD = "refresh_token"
# What a placeholder these requests cannot use is told instead of core.LATER_ROOTS, whose advice
# (use an account of a token type) is wrong for the request that gets the token.
SIGN_IN_REASONS = {"token": "uses ${token}, which the sign-in request cannot use: it is the "
                            "request that gets the token"}
OAUTH_REASONS = {
    "token": "uses ${token}, which the token and refresh requests cannot use: they are the "
             "requests that get the token",
    "username": "uses ${username}, which an OAuth account does not have; type the client id "
                "into the token request parameters, or into client_id when client_authentication "
                "is basic",
    "password": "uses ${password}, which an OAuth account does not have; the app adds the "
                "client secret to the token and refresh requests itself",
}
API_TOKEN_IN_TEMPLATE = ("the secret api_token of a token account cannot be used as "
                         "${secret:api_token}; use ${token}")
OAUTH_SECRET_IN_TEMPLATE = ("the secret %s of an OAuth account is sent with the token request "
                            "only; it cannot be used in a template")
# A token account's header value: what it is told about the sign-in names it does not have.
TOKEN_REASONS = {
    "username": "uses ${username}, which a token account does not have",
    "password": "uses ${password}, which a token account does not have; type the token into the "
                "API token field",
}
# What the write-back of a rotated refresh token needs of the input's session. Observed on a live
# Splunk (see the README's "What a role needs"): a role that holds only one of the
# capabilities (edit_storage_passwords, admin_all_objects) is refused with HTTP 403, because this
# app's [passwords] write access is admin and sc_admin; both together are allowed, and so is the
# input's own session.
WRITE_ACCESS = "write access to this app's storage/passwords (the admin and sc_admin roles have it)"


# ---------------------------------------------------------------- errors

class AuthError(Exception):
    """Signing in failed. ``safe_text`` is safe to log and to show."""

    def __init__(self, safe_text):
        Exception.__init__(self, safe_text)
        self.safe_text = safe_text


class AuthRejected(AuthError):
    def __init__(self, text=None):
        AuthError.__init__(self, text or "the server answered HTTP 401 again after signing in "
                                         "again; check the credentials")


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

def _lower_escapes(text):
    """``text`` with its percent escapes in lower case (``%2f``), which a server may answer with."""
    return re.sub("%[0-9A-F]{2}", lambda found: found.group().lower(), text)


# What an answer can write in place of a character. Which characters a server escapes, and which of
# the spellings it takes, is its own choice, so a value is looked for in the text as these read it
# too, and never by a list of spellings. Each pattern reads a character of the text once: any number
# of leading zeros costs no more than its length.
_XML_REFERENCE = re.compile(r"&(?:#0*([1-9][0-9]{0,6})|#[xX]0*([1-9a-fA-F][0-9a-fA-F]{0,5})|([A-Za-z][A-Za-z0-9]{1,31}));")
_JSON_ESCAPE = re.compile(r'\\(?:u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|["\\/bfnrt])')
# The same after a backslash that is no part of the JSON, which would else pair with the first of it.
_JSON_AFTER_BACKSLASH = re.compile(r"(?<!\\)\\(?=\\(?:\\\\)*(?!\\))|" + _JSON_ESCAPE.pattern)
_PERCENT_ESCAPE = re.compile(r"%[0-7][0-9a-fA-F]|%[c-fC-F][0-9a-fA-F](?:%[89abAB][0-9a-fA-F]){1,3}")


def _referred(match):
    """The character of an XML or HTML reference: ``&amp;``, ``&#38;``, ``&#038;``, ``&#x26;``."""
    decimal, hexadecimal, name = match.groups()
    if name:
        return html.entities.html5.get(name + ";", match.group())
    number = int(decimal) if decimal else int(hexadecimal, 16)
    return chr(number) if number <= 0x10FFFF else match.group()


# The lone backslash is the one before the JSON (_JSON_AFTER_BACKSLASH), and stays.
_JSON_CHARACTERS = {"\\": "\\", "\\\\": "\\", '\\"': '"', "\\/": "/", "\\b": "\b", "\\f": "\f", "\\n": "\n", "\\r": "\r",
                    "\\t": "\t"}


def _json_escaped(match):
    # Any other is a \u escape, or two that json joins into one character.
    return _JSON_CHARACTERS.get(match.group()) or json.loads('"%s"' % match.group())


def _percent_escaped(match):
    try:
        return bytes.fromhex(match.group().replace("%", "")).decode("utf-8")
    except UnicodeDecodeError:
        return match.group()


_ESCAPES = ((_XML_REFERENCE, _referred), (_JSON_ESCAPE, _json_escaped),
            (_JSON_AFTER_BACKSLASH, _json_escaped), (_PERCENT_ESCAPE, _percent_escaped))
# How many escapes inside one another are read: an event is JSON text, so XML in a field of it, or
# JSON in a string of it, is escaped twice.
_ESCAPE_DEPTH = 2


def _spans_before(text, pattern, read, spans):
    """``spans`` of what ``pattern.sub(read, text)`` gave, as spans of ``text``. One that starts or
    ends inside what an escape stands for takes the whole escape."""
    starts, escapes, shift = [], [], 0
    for match in pattern.finditer(text):
        start = match.start() - shift
        length = len(read(match))
        starts.append(start)
        escapes.append((start + length, match.start(), match.end()))
        shift = match.end() - start - length

    def place(at):
        """Where the character at ``at`` comes from: (start, end)."""
        index = bisect.bisect_right(starts, at) - 1
        if index < 0:
            return at, at + 1
        read_end, start, end = escapes[index]
        return (start, end) if at < read_end else (end + at - read_end, end + at - read_end + 1)
    return [(place(start)[0], place(end - 1)[1]) for start, end in spans]


def _base64_spellings(encoded):
    """``encoded``, which is padded standard base64, as encoders write it: in that alphabet and in
    the URL-safe one (``-`` and ``_``), each with its padding and without."""
    url_safe = encoded.replace("+", "-").replace("/", "_")
    return {encoded, url_safe, encoded.rstrip("="), url_safe.rstrip("=")}


def _with_url_escapes(forms):
    """``forms``, and each as a URL escapes it (``=``, ``+`` and ``/`` of base64)."""
    # Only base64 text comes here, which is ASCII: half a surrogate pair cannot reach quote.
    return forms | {urllib.parse.quote(form, safe="") for form in forms}


class Redactor(object):
    """Masks registered values in text. ``add`` takes a value and registers
    the forms it can take in a URL, in JSON, in hex and in base64 (of itself, of
    its URL and JSON forms, and of its own base64), the base64 in either alphabet,
    with padding and without. ``redact`` finds each of them also where the text
    holds it escaped as XML, JSON or a URL does."""

    def __init__(self, min_length=MIN_REDACT_LENGTH):
        # A log keeps the default (a 1-3 character value would mask half of every line); the
        # test run shows what a person reads and passes 1, so no secret of any length is shown.
        self._min = min_length
        self.clear()

    def clear(self):
        self._values = set()
        self._respelled = set()  # those of the values that are looked for in escaped text too
        self._pattern = self._respelled_pattern = None

    def add(self, value, respelled=True):
        """Register ``value``. ``respelled`` False leaves out its hex, its base64 twice and
        the lower-case escapes, and looks for the rest only in the text as it stands: for the lines
        of a private key, which never leaves the app, so no API can answer with another spelling of
        them, and each costs time on every record."""
        if not isinstance(value, str) or len(value) < self._min:
            return
        forms = {
            value,
            json.dumps(value)[1:-1],
            json.dumps(value, ensure_ascii=False)[1:-1],
        }
        try:
            forms.add(urllib.parse.quote(value, safe=""))
            forms.add(urllib.parse.quote_plus(value))
        except UnicodeEncodeError:
            # An unpaired surrogate (JSON accepts "\ud800"): nothing can send its URL form, and
            # an add that raised would end the run before the raw and JSON forms were masked.
            pass
        # The template's base64 filter, alone or after urlencode or json, and an API that echoes
        # what it was sent: base64 is trivially reversed, so each form is masked in base64 too, as
        # any encoder writes it, and in the percent-encoded spelling of that. A deeper chain is
        # reported by the template (SecretResolver.encoded), but for the value's own base64 twice,
        # and its hex, which an API can answer with whatever it was sent.
        for form in list(forms):
            try:
                encoded = base64.b64encode(form.encode("utf-8")).decode("ascii")
            except UnicodeEncodeError:
                # An unpaired surrogate: the template refuses such a value before sending, so
                # there is no base64 of it to echo; the raw and JSON forms stay.
                continue
            forms |= _with_url_escapes(_base64_spellings(encoded))
        # A value that was encoded before it came here (the bytes of an HMAC key, a Basic
        # credential, a template's chain) is written by other encoders in the other ways too.
        own = _base64_spellings(value) if _PADDED_BASE64.match(value) else set()
        forms |= _with_url_escapes(own)
        if respelled:
            # A form's + for a space, where the server escapes fewer characters than quote_plus does.
            forms.add(value.replace(" ", "+"))
            try:
                raw = value.encode("utf-8")
            except UnicodeEncodeError:
                pass  # as above: no bytes, so no hex and no base64 of them
            else:
                forms.update((raw.hex(), raw.hex().upper()))
                # Twice: an API that writes base64 one way is likely to write it so both times.
                for once in own | _base64_spellings(base64.b64encode(raw).decode("ascii")):
                    twice = base64.b64encode(once.encode("ascii")).decode("ascii")
                    forms |= _with_url_escapes(_base64_spellings(twice))
            # Read as an escape too, but not where a lone % before it takes its first characters.
            forms |= {_lower_escapes(form) for form in forms}
        forms = {form for form in forms if len(form) >= self._min}
        if forms <= (self._respelled if respelled else self._values):
            return
        self._values |= forms
        if respelled:
            self._respelled |= forms
        self._pattern = None

    @property
    def active(self):
        return bool(self._values)

    def redact(self, text):
        if not self._values or not isinstance(text, str):
            return text
        # Built on first use, not by each add: a service account's key is registered line by line,
        # and compiling every value again for each took seconds of a run.
        if self._pattern is None:
            self._pattern = self._compiled(self._values)
            self._respelled_pattern = (self._pattern if self._respelled == self._values
                                       else self._compiled(self._respelled))
        # Overlapping occurrences are masked as one: "abcd1234" and "1234wxyz" in "abcd1234wxyz"
        # must not leave "wxyz" shown. Two that only touch stay two masks.
        spans = []
        for start, end in sorted(self._found(text)):
            if spans and start < spans[-1][1]:
                if end > spans[-1][1]:
                    spans[-1][1] = end
            else:
                spans.append([start, end])
        if not spans:
            return text
        out, at = [], 0
        for start, end in spans:
            out.append(text[at:start])
            out.append(MASK)
            at = end
        out.append(text[at:])
        return "".join(out)

    @staticmethod
    def _compiled(forms):
        """A pattern that finds each of ``forms``, or None when there is none."""
        if not forms:
            return None
        # A form that begins with another is written as that one and what follows it: base64 is
        # looked for without its padding and with it, and each alternative costs time at every
        # character of a record. Longest first, so a header value is masked whole rather than
        # leaving the scheme word of "Bearer <token>" half-masked. Forms of which neither begins
        # with the other never match at one place, so their order does not matter.
        groups = []
        for form in sorted(forms):  # a form sorts before those that begin with it
            if groups and form.startswith(groups[-1][0]):
                groups[-1][1].append(form[len(groups[-1][0]):])
            else:
                groups.append((form, []))

        def longest_first(some):
            return "|".join(re.escape(one) for one in sorted(some, key=len, reverse=True))
        return re.compile("(?=(" + "|".join(
            re.escape(first) + ("(?:%s)?" % longest_first(rests) if rests else "")
            for first, rests in groups) + "))")

    def _found(self, text):
        """The (start, end) of every registered form in ``text``: as it stands, and as it reads
        with its escapes replaced by the characters they stand for."""
        found, seen = [], {text}
        # (a reading of the text, the steps that led to it: the text before each, and its escape)
        readings = [(text, ())]
        for depth in range(_ESCAPE_DEPTH + 1):
            deeper = []
            for reading, steps in readings:
                # A lookahead does not consume the text, so one that starts inside another is found.
                pattern = self._respelled_pattern if steps else self._pattern
                spans = [(match.start(), match.end(1)) for match in pattern.finditer(reading)]
                if spans:
                    for step in reversed(steps):
                        spans = _spans_before(*step, spans)
                    found.extend(spans)
                if depth == _ESCAPE_DEPTH or self._respelled_pattern is None:
                    continue
                for escape, read in _ESCAPES:
                    plain = escape.sub(read, reading)
                    if plain not in seen:
                        seen.add(plain)
                        deeper.append((plain, steps + ((reading, escape, read),)))
            readings = deeper
        return found


class SecretResolver(object):
    """What a template's ``${secret:<name>}`` calls: it returns the secret, and the template
    reports each encoding it applied to a secret, a token or a password (``encoded``), so a
    chain such as ``|base64|base64|base64`` is masked too, which the redactor cannot guess."""

    def __init__(self, resolve, register):
        self._resolve = resolve
        self._register = register

    def __call__(self, name):
        return self._resolve(name)

    def encoded(self, text):
        self._register(text)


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
    "uses_password", "scopes", "subject", "client_secret_param", "token_params", "refresh_url",
    "refresh_params", "refresh_token_field", "rotate",
    "hmac_algorithm", "hmac_encoding", "sign_template", "signature_header", "signature_template",
    "timestamp_header", "nonce_header", "token_location", "client_authentication", "client_id",
    "hmac_key_encoding",
], defaults=((), "", "", [], "", [], "", False, "", "", None, "", None, "", "", "header",
             "post", "", ""))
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


def auth_headers(auth):
    """Every header an account sets on the collector's requests."""
    if auth.type == "hmac":
        return [name for name in (auth.signature_header, auth.timestamp_header, auth.nonce_header)
                if name]
    if auth.type == "token" and auth.token_location == "body":
        return []
    return [auth.auth_header]


def account_type(raw):
    """The ``authentication`` type of an account's raw settings."""
    kind = _text(raw, "authentication").lower() or "none"
    if kind not in core.AUTH_TYPES:
        raise core.SettingError("authentication", "must be one of %s" % ", ".join(core.AUTH_TYPES))
    return kind


# The secrets of an account that no template of its collectors may read, by account type, with what
# the refusal says. The save-time check and the run's resolver both read this table, so the form and
# the log say the same thing.
RESERVED_SECRETS = {
    # Both are sent to the token server by the app itself: a template that could read one would
    # send it to the API being collected.
    "oauth": {name: OAUTH_SECRET_IN_TEMPLATE % name
              for name in ("client_secret", "refresh_token")},
    # The key only signs: a template that could read it would send it to the API.
    "hmac": {"hmac_key": HMAC_KEY_IN_TEMPLATE},
    # One way to write it: ${token} is the checked, trimmed value.
    "token": {"api_token": API_TOKEN_IN_TEMPLATE},
    # The key only signs the token request: a template that could read it would send the private
    # key to the API being collected.
    "google_service_account": {
        "service_account_key": "the secret service_account_key of a Google service account signs "
                               "the token request only; it cannot be used in a template"},
}


def _request_templates(settings):
    """``(setting name, text)`` of every template the collect or discover request of ``settings``
    renders."""
    prefix = settings.prefix
    yield prefix + "_url", settings.collect_url
    for name, value in settings.params:
        yield prefix + "_params", name
        yield prefix + "_params", value
    for _, value in settings.headers:
        yield prefix + "_headers", value
    # A body left over under another collect_method is never rendered.
    if settings.method in ("post_with_body", "other"):
        yield prefix + "_body", settings.body


def refuse_reserved_secrets(kind, settings):
    """Raise ``SettingError``, naming the setting, when a template of ``settings`` (a
    ``core.parse_settings`` result) reads a secret that an account of type ``kind`` keeps to
    itself. The parsed templates are read, not rendered, so a branch the sample values do not
    take counts too."""
    if kind not in RESERVED_SECRETS:
        return
    for setting, text in _request_templates(settings):
        _refuse_reserved(kind, setting, template.parse_template(text).secret_names)


def _refuse_reserved(kind, setting, secret_names):
    reserved = RESERVED_SECRETS.get(kind, {})
    for name in sorted(secret_names):
        if name in reserved:
            raise core.SettingError(setting, reserved[name])


def _account_templates(auth):
    """``(setting, parsed template)`` of every template of the account itself that could read a
    secret its type keeps: those of an OAuth, HMAC or token account."""
    if auth.type == "oauth":
        for setting, pairs in (("auth_request_params", auth.token_params),
                               ("refresh_grant_params", auth.refresh_params)):
            for name, value in pairs:
                yield setting, template.parse_template(name)
                yield setting, template.parse_template(value)
        # Header names are literal text.
        for _, value in auth.login_headers:
            yield "auth_request_headers", template.parse_template(value)
    if auth.type == "hmac":
        yield "hmac_string_to_sign", auth.sign_template
        yield "hmac_signature_expression", auth.signature_template
    elif auth.type in ("oauth", "token"):
        yield "authorize_expression", auth.authorize_template


def check_against_collector(auth, settings, pagination=None):
    """What an account and a collector must agree on: the header the account
    sets for the collector's requests must not also be one of its headers,
    because a second one would be replaced without a word; a token that the
    account sends in the body must have a place in what the collector sends; and
    no template may read a secret the account keeps to itself.

    ``settings`` is the collector's ``core.parse_settings`` result and ``pagination`` its
    ``parse_pagination`` result."""
    if auth.type == "token" and auth.token_location == "body":
        _require_token_in_body(settings, pagination)
    if auth.type != "none":
        for name in auth_headers(auth):
            _refuse_header_clash(settings, name)
    # After the header clash: removing a clashing header settles both.
    refuse_reserved_secrets(auth.type, settings)


def _uses_token(text):
    """Whether a template that already parsed reads ${token} ($${token} is literal text)."""
    return "token" in template.parse_template(text).roots


def _set_by_pagination(pagination):
    """The parameter names pagination sends, which replace the collector's own."""
    if pagination is None:
        return set()
    if pagination.type == "offset_limit":
        return {pagination.offset_field, pagination.limit_field}
    if pagination.type == "page_size":
        return {pagination.page_field, pagination.size_field}
    # From the second page on, a next-page value is sent under next_parameter.
    return {pagination.next_parameter} if pagination.next_parameter else set()


def _require_token_in_body(settings, pagination):
    """Refuse a collector whose requests would go out without the token of an account
    that sends it in the body: the API would answer 401 on every run."""
    if settings.method == "get":
        raise core.SettingError("collect_method", "is get, which sends no body, and the account "
                                "sends its token in the body; use post or post_with_body, or set "
                                "the account's token_location (Where the token goes) to "
                                "header")
    if settings.method == "post":
        query = urllib.parse.urlsplit(settings.collect_url).query
        in_url = {name for name, _ in urllib.parse.parse_qsl(query, keep_blank_values=True)}
        # A parameter named like one in the URL is dropped when the request is built, and
        # one named like a paging parameter is replaced.
        in_url |= _set_by_pagination(pagination)
        if any(name not in in_url and (_uses_token(name) or _uses_token(value))
               for name, value in settings.params):
            return
        raise core.SettingError("collect_params", "must contain ${token}: the account sends its "
                                "token in the body, which with collect_method = post is these "
                                "parameters (one already named in the URL, or by pagination, is "
                                "not sent)")
    if not _uses_token(settings.body):
        raise core.SettingError("collect_body", "must contain ${token}: the account sends its "
                                "token in the body (with this collect_method the parameters go "
                                "in the URL)")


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
    if kind == "oauth":
        return _parse_oauth(raw)
    if kind == "token":
        return _parse_token(raw)
    if kind == "hmac":
        return _parse_hmac(raw)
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
    body_template = core.compile_template(body_text, "login_body", roots=LOGIN_ROOTS,
                                          no_state=core.SIGN_IN_NO_STATE, reasons=SIGN_IN_REASONS)

    headers = core.parse_pairs(_text(raw, "auth_request_headers"), "auth_request_headers",
                               LOGIN_ROOTS, reasons=SIGN_IN_REASONS)
    uses_password = "password" in body_template.roots
    for _, value in headers:
        uses_password = uses_password or "password" in core.compile_template(
            value, "auth_request_headers", roots=LOGIN_ROOTS, no_state=core.SIGN_IN_NO_STATE,
            reasons=SIGN_IN_REASONS).roots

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


def _dotted_path(raw, name, default):
    """A dotted path into a JSON answer (blank: ``default``)."""
    path = _text(raw, name) or default
    if len(path) > core.MAX_DATA_FIELD_LENGTH or any(
            not part or any(ord(c) < 32 or ord(c) == 127 for c in part)
            for part in path.split(".")):
        raise core.SettingError(name, "must be a dotted path such as data.token with no empty "
                                      "part, at most %d characters" % core.MAX_DATA_FIELD_LENGTH)
    return path


# Why a form field of this name is refused: the app sends the value itself, and a second copy would
# go beside the real one (RFC 6749, section 2.3: one method of client authentication a request).
ADDED_BY_APP = "is added by the app from the account's secret; remove it"
ID_IN_HEADER = ("is sent in the Authorization header when client_authentication is basic; put the "
                "client id in client_id and remove this entry")
SECRET_IN_HEADER = ("is sent in the Authorization header when client_authentication is basic; the "
                    "app adds it from the account's secret; remove this entry")


def _added_names(client_authentication, secret_param):
    """``{form field name: why it is refused}`` for the client credentials an account sends."""
    if client_authentication != "basic":
        return {secret_param: ADDED_BY_APP}
    names = {"client_id": ID_IN_HEADER, "client_secret": SECRET_IN_HEADER}
    if secret_param:
        # Not over client_id: that entry is the id, whatever the left-over setting says.
        names.setdefault(secret_param, SECRET_IN_HEADER)
    return names


def _form_pairs(raw, name, default, reserved):
    """The form fields of a token or refresh request: ``[(name, value)]``.
    ``reserved`` maps each name the app sends itself to why a pair must not use it."""
    text = _text(raw, name)
    pairs = core.parse_pairs(text or default, name, OAUTH_ROOTS, reasons=OAUTH_REASONS)
    seen = set()
    for number, (key, value) in enumerate(pairs, 1):
        _storable(key, name)
        _storable(value, name)
        if key in reserved and not text:
            # The clash is with a default the admin did not type: name what they did type.
            raise core.SettingError("client_secret_param", "%s is already sent by the default "
                                                           "of %s; choose another name"
                                    % (key, name))
        if key in reserved:
            raise core.SettingError(name, "entry %d: %s %s" % (number, key, reserved[key]))
        if key in seen:
            raise core.SettingError(name, "entry %d: this name is listed twice" % number)
        seen.add(key)
    return pairs


def _parse_authorize(raw, reasons=OAUTH_REASONS):
    """``(auth_header, authorize_template)`` of a type that sends a token in a header."""
    auth_header = _header_name(raw, "auth_header", DEFAULT_AUTH_HEADER)
    if auth_header.lower() in HOP_BY_HOP:
        raise core.SettingError("auth_header", "is set by the request itself and cannot carry "
                                               "the token")
    authorize = _text(raw, "authorize_expression") or DEFAULT_AUTHORIZE
    if len(authorize) > core.MAX_VALUE_LENGTH:
        raise core.SettingError("authorize_expression", "must be at most %d characters"
                                % core.MAX_VALUE_LENGTH)
    template_ = core.compile_template(authorize, "authorize_expression", roots=AUTHORIZE_ROOTS,
                                      no_state=core.SIGN_IN_NO_STATE, reasons=reasons)
    if "token" not in template_.roots:
        raise core.SettingError("authorize_expression", "must contain ${token}, where the token "
                                                        "goes")
    return auth_header, template_


def _https_setting(raw, name):
    url = _text(raw, name)
    if "${" in url:
        raise core.SettingError(name, "position %d: takes no placeholders; type the URL out"
                                % (url.index("${") + 1))
    if url:
        core.check_https_url(url, name)
    return url


def _client_id(raw):
    """The client id of an account that uses HTTP Basic."""
    value = _text(raw, "client_id")
    if not value:
        raise core.SettingError("client_id", "is required when client_authentication is basic")
    if len(value) > MAX_CLIENT_ID_LENGTH:
        raise core.SettingError("client_id", "must be at most %d characters" % MAX_CLIENT_ID_LENGTH)
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise core.SettingError("client_id", "must not contain control characters")
    if "${" in value:
        raise core.SettingError("client_id", "position %d: takes no placeholders; type the client "
                                             "id out" % (value.index("${") + 1))
    return value


def _secret_param(raw):
    """The form field the client secret is sent as."""
    secret_param = _text(raw, "client_secret_param") or DEFAULT_CLIENT_SECRET_PARAM
    if len(secret_param) > core.MAX_NAME_LENGTH:
        raise core.SettingError("client_secret_param", "must be at most %d characters"
                                % core.MAX_NAME_LENGTH)
    if any(ord(c) < 32 or ord(c) == 127 for c in secret_param):
        raise core.SettingError("client_secret_param", "must not contain control characters")
    if secret_param == REFRESH_FIELD:
        # The refresh request would carry two refresh_token fields, one of them the client
        # secret, and a server that reads that one would take the secret for the token.
        raise core.SettingError("client_secret_param", "cannot be refresh_token: the refresh "
                                                       "request sends the refresh token under "
                                                       "that name")
    return secret_param


def _leftover_secret_param(raw):
    """The field name left over on an account that uses HTTP Basic, where the setting is not
    used: only one more name a form field may not have, so nothing in it can block a save."""
    value = raw.get("client_secret_param")
    value = value.strip() if isinstance(value, str) else ""
    # grant_type is what the default parameters send, and a token request may send a refresh_token
    # of its own: neither is a client secret's name.
    return "" if value in ("grant_type", REFRESH_FIELD) else value


def _parse_oauth(raw):
    method = _choice(raw, "client_authentication", CLIENT_AUTHENTICATION, "post")
    login_url = _https_setting(raw, "login_url")
    if not login_url:
        # Say what the setting must be, as the sign-in type does for an empty one.
        core.check_https_url(login_url, "login_url")
    refresh_url = _https_setting(raw, "refresh_url")
    if method == "basic":
        client_id, secret_param = _client_id(raw), _leftover_secret_param(raw)
    else:
        client_id, secret_param = "", _secret_param(raw)
    reserved = _added_names(method, secret_param)
    token_params = _form_pairs(raw, "auth_request_params", DEFAULT_TOKEN_PARAMS, reserved)
    refresh_params = _form_pairs(raw, "refresh_grant_params", DEFAULT_REFRESH_PARAMS,
                                 dict(reserved, **{REFRESH_FIELD: ADDED_BY_APP}))
    attribute = _dotted_path(raw, "token_attribute", DEFAULT_ACCESS_TOKEN_FIELD)
    refresh_field = _dotted_path(raw, "refresh_token_field", DEFAULT_REFRESH_TOKEN_FIELD)
    rotate = core.parse_flag(raw, "rotate_refresh_token", False)
    headers = core.parse_pairs(_text(raw, "auth_request_headers"), "auth_request_headers",
                               OAUTH_ROOTS, reasons=OAUTH_REASONS)
    for number, (header, value) in enumerate(headers, 1):
        _storable(value, "auth_request_headers")
        if method == "basic" and header.lower() == "authorization":
            raise core.SettingError(
                "auth_request_headers", "entry %d: the Authorization header holds the client id "
                                        "and client secret when client_authentication is basic; "
                                        "remove this entry" % number)
    auth_header, authorize_template = _parse_authorize(raw)
    result = NO_AUTH._replace(
        type="oauth", login_url=login_url, login_headers=headers, token_attribute=attribute,
        auth_header=auth_header, authorize_template=authorize_template,
        client_secret_param=secret_param, token_params=token_params, refresh_url=refresh_url,
        refresh_params=refresh_params, refresh_token_field=refresh_field, rotate=rotate,
        client_authentication=method, client_id=client_id)
    check_with_samples(result)
    return result


def _choice(raw, name, allowed, default):
    value = _text(raw, name).lower() or default
    if value not in [word for word, _ in allowed]:
        raise core.SettingError(name, "must be one of %s" % ", ".join(word for word, _ in allowed))
    return value


def _parse_token(raw):
    location = _choice(raw, "token_location", TOKEN_LOCATIONS, "header")
    if location == "body":
        # The header settings are not read: nothing left over in them can block the save.
        return NO_AUTH._replace(type="token", token_location=location)
    auth_header, authorize_template = _parse_authorize(raw, TOKEN_REASONS)
    result = NO_AUTH._replace(type="token", token_location=location, auth_header=auth_header,
                              authorize_template=authorize_template)
    check_with_samples(result)
    return result


def _unescaped(parsed):
    """The template with ``\\n`` read as a line break and ``\\\\`` as one backslash in its
    literal text only: a value that holds a backslash and an n is never changed, because
    only the typed parts of a template are read. Any other backslash stays as typed."""
    def one(part):
        out, index = [], 0
        while index < len(part):
            char = part[index]
            pair = part[index:index + 2]
            if char == "\\" and pair == "\\n":
                out.append("\n")
                index += 2
            elif char == "\\" and pair == "\\\\":
                out.append("\\")
                index += 2
            else:
                out.append(char)
                index += 1
        return "".join(out)

    # The secret names too: the check of what an account may read goes by them.
    return template.Template([one(p) if isinstance(p, str) else p for p in parsed.parts],
                             parsed.root_uses, parsed.field_uses, parsed.deep_uses,
                             parsed.secret_names)


def _hmac_text(raw, name, default, roots):
    """A typed, templated text of an HMAC account, compiled; blank is ``default``."""
    text = _text(raw, name) or default
    if len(text) > core.MAX_VALUE_LENGTH:
        raise core.SettingError(name, "must be at most %d characters" % core.MAX_VALUE_LENGTH)
    parsed = core.compile_template(text, name, roots=roots, no_state=core.SIGN_IN_NO_STATE,
                                   reasons=HMAC_REASONS)
    for root, position in parsed.field_uses:
        # Every value here is one piece of text: a field after it would come out empty and
        # the signature would silently cover less than the server's does.
        raise core.SettingError(name, "position %d: ${%s} is a single value and has no fields; "
                                      "remove the part after the dot" % (position, root))
    return parsed


def _hmac_header(raw, name, default, what):
    value = _header_name(raw, name, default)
    if value.lower() in HOP_BY_HOP:
        raise core.SettingError(name, "is set by the request itself and cannot carry the %s"
                                % what)
    return value


def _parse_hmac(raw):
    algorithm = _choice(raw, "hmac_algorithm", HMAC_ALGORITHMS, "sha256")
    encoding = _choice(raw, "hmac_encoding", HMAC_ENCODINGS, "hex")
    key_encoding = _choice(raw, "hmac_key_encoding", HMAC_KEY_ENCODINGS, "text")
    typed = raw.get("hmac_string_to_sign")
    if isinstance(typed, str) and len(typed.strip().splitlines()) > 1:
        # Stored one line each: how a conf file round-trips a line break was never observed.
        raise core.SettingError("hmac_string_to_sign", "must be one line; write \\n where the "
                                                       "string to sign has a line break")
    sign_template = _unescaped(_hmac_text(raw, "hmac_string_to_sign", DEFAULT_STRING_TO_SIGN,
                                          HMAC_ROOTS))
    signature_template = _hmac_text(raw, "hmac_signature_expression", DEFAULT_SIGNATURE_EXPRESSION,
                                    HMAC_VALUE_ROOTS)
    if "signature" not in signature_template.roots:
        raise core.SettingError("hmac_signature_expression", "must contain ${signature}, where "
                                                             "the signature goes")
    signature_header = _hmac_header(raw, "hmac_signature_header", DEFAULT_SIGNATURE_HEADER,
                                    "signature")
    timestamp_header = _hmac_header(raw, "hmac_timestamp_header", DEFAULT_TIMESTAMP_HEADER,
                                    "timestamp")
    nonce_header = _hmac_header(raw, "hmac_nonce_header", "", "nonce")
    if timestamp_header.lower() == signature_header.lower():
        raise core.SettingError("hmac_timestamp_header", "must differ from hmac_signature_header")
    if nonce_header and nonce_header.lower() in (signature_header.lower(),
                                                 timestamp_header.lower()):
        raise core.SettingError("hmac_nonce_header",
                                "must differ from hmac_signature_header and hmac_timestamp_header")
    if "nonce" in sign_template.roots and not nonce_header \
            and "nonce" not in signature_template.roots:
        raise core.SettingError("hmac_nonce_header", "is blank, and hmac_string_to_sign uses "
                                                     "${nonce}: set a nonce header, or put ${nonce} "
                                                     "in hmac_signature_expression, so the server "
                                                     "can check the signature")
    result = NO_AUTH._replace(
        type="hmac", auth_header=signature_header, hmac_algorithm=algorithm,
        hmac_encoding=encoding, sign_template=sign_template, signature_header=signature_header,
        signature_template=signature_template, timestamp_header=timestamp_header,
        nonce_header=nonce_header, hmac_key_encoding=key_encoding)
    check_with_samples(result)
    return result


def required_secrets(auth):
    """The type secrets an account must hold for its settings to work: the
    password of a basic account, and of a login one that uses ``${password}``."""
    if auth.type == "basic" or (auth.type == "login" and auth.uses_password):
        return ("password",)
    if auth.type == "google_service_account":
        return ("service_account_key",)
    if auth.type == "oauth":
        return ("client_secret",)
    if auth.type == "hmac":
        return ("hmac_key",)
    if auth.type == "token":
        return ("api_token",)
    return ()


def optional_secrets(auth):
    """The type secrets an account may hold and works without: an OAuth account's
    refresh token (a save keeps it, and an admin may set or delete it)."""
    return OPTIONAL_SECRETS.get(auth.type, ())


def check_with_samples(auth):
    """Build the sign-in request and the token header once with sample values,
    as ``core.check_with_samples`` does for the collect request, so a template
    that parses but can only fail at sign-in (``${'abc'|iso8601}`` in
    login_body) is refused when the collector is saved, with the message the
    run would have logged. The user name is the saved one; the password, every
    secret and the token are ``core.SAMPLE_VALUE``, and no secret is read."""
    def sample(_name):
        return core.SAMPLE_VALUE

    # A secret the type keeps to itself is refused from the parsed templates, so a branch the
    # sample values do not take counts, and so does the refresh request of an account that has
    # no refresh token. The setting is named: the account form marks that field.
    for setting, parsed in _account_templates(auth):
        _refuse_reserved(auth.type, setting, parsed.secret_names)
    if auth.type == "google_service_account":
        # Nothing here is templated by the admin: the header is Bearer ${token}.
        return
    if auth.type == "token":
        if auth.token_location == "header":
            authorization_value(auth, core.SAMPLE_VALUE, sample)
        return
    if auth.type == "hmac":
        # The string to sign first, on its own, so a refusal names it and not the header value.
        string_to_sign(auth, sign_context(SAMPLE_REQUEST, 1700000000, "0" * 32, sample))
        # A key of one byte, not a sample to decode: the sample text is no base64 or hex.
        sign_request(auth, SAMPLE_REQUEST, b"1", 1700000000, "0" * 32, sample)
        return
    if auth.type == "oauth":
        build_token_request(auth, core.SAMPLE_VALUE, sample)
        build_refresh_request(auth, core.SAMPLE_VALUE, core.SAMPLE_VALUE, sample)
        authorization_value(auth, core.SAMPLE_VALUE, sample)
        return
    build_login_request(auth, core.SAMPLE_VALUE, sample)
    authorization_value(auth, core.SAMPLE_VALUE, sample)


# ------------------------------------------------------------------- hmac

SAMPLE_REQUEST = core.PreparedRequest("GET", "https://example.test/path?a=1", [], None)


def canonical_query(url):
    """The query of ``url`` with its parameters sorted by name (then value) and URL-encoded,
    a space as ``+``: the same form whatever order or escapes the URL was written with."""
    pairs = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True)
    return urllib.parse.urlencode(sorted(pairs))


def sign_context(prepared, timestamp, nonce, resolver):
    """The values a string to sign is rendered from, for one request."""
    body = prepared.body or b""
    return {
        "method": prepared.method.upper(),
        "path": urllib.parse.urlsplit(prepared.url).path or "/",
        "query": canonical_query(prepared.url),
        # The body was encoded from text, so this cannot lose anything; ``replace`` only
        # makes sure a signature never fails on a body.
        "body": body.decode("utf-8", "replace"),
        "body_sha256": hashlib.sha256(body).hexdigest(),
        "timestamp": str(int(timestamp)),
        "nonce": nonce,
        "secret": resolver,
    }


def string_to_sign(auth, context):
    return core.render_template(auth.sign_template, context, "hmac_string_to_sign")


def decode_hmac_key(encoding, text):
    """The bytes a request is signed with, from the key as it is stored and its account's
    ``hmac_key_encoding``. A text key is its own UTF-8 bytes, exactly; around a base64 or hex one
    whitespace is ignored. Raises ``core.SettingError`` for ``hmac_key``, whose text never holds
    any part of the key (no decoding error is raised or chained: it could)."""
    if encoding == "text":
        if not text:
            raise core.SettingError("hmac_key", "is blank; type the key")
        # Only what cannot be encoded is refused: whatever else a stored key holds was signed
        # with before this setting existed, and still is.
        try:
            return text.encode("utf-8")
        except UnicodeEncodeError:
            raise core.SettingError("hmac_key", "holds a character that cannot be stored (an "
                                                "unpaired surrogate); remove it") from None
    text = text.strip()
    if not text:
        raise core.SettingError("hmac_key", "is blank; type the key in %s, as hmac_key_encoding "
                                            "says it is" % encoding)
    if not HMAC_KEY_FORMS[encoding].match(text):
        raise core.SettingError("hmac_key", HMAC_KEY_RULES[encoding])
    return base64.b64decode(text) if encoding == "base64" else bytes.fromhex(text)


def hmac_signature(algorithm, encoding, key, text):
    """The signature of ``text`` (as UTF-8) under the bytes ``key``, as hex (lower case) or
    standard base64."""
    try:
        digest = hmac.new(key, text.encode("utf-8"), HMAC_DIGESTS[algorithm]).digest()
    except UnicodeEncodeError:
        raise AuthError("the string to sign holds a character that cannot be used as text") from None
    if encoding == "base64":
        return base64.b64encode(digest).decode("ascii")
    return digest.hex()


def sign_request(auth, prepared, key, timestamp, nonce, resolver):
    """``prepared`` with the signature, timestamp and (when set) nonce headers added. ``key`` is
    the bytes to sign with (``decode_hmac_key``)."""
    context = sign_context(prepared, timestamp, nonce, resolver)
    signature = hmac_signature(auth.hmac_algorithm, auth.hmac_encoding, key,
                               string_to_sign(auth, context))
    value = core.render_template(auth.signature_template, {
        "signature": signature, "timestamp": context["timestamp"], "nonce": nonce,
        "secret": resolver}, "hmac_signature_expression").strip()
    if len(value) > core.MAX_VALUE_LENGTH:
        raise core.SettingError("hmac_signature_expression",
                                "the value after replacement is longer than %d characters; "
                                "shorten it" % core.MAX_VALUE_LENGTH)
    if any(ord(c) > 126 or (ord(c) < 32 and c != "\t") for c in value):
        raise core.SettingError("hmac_signature_expression",
                                "the value after replacement holds a line break, a control "
                                "character or a non-ASCII character, which a header cannot carry")
    headers = [(auth.signature_header, value), (auth.timestamp_header, context["timestamp"])]
    if auth.nonce_header:
        headers.append((auth.nonce_header, nonce))
    return prepared._replace(headers=list(prepared.headers) + headers)


# ------------------------------------------------------------------ login

def _render_headers(pairs, context, roots):
    """The headers of a token or sign-in request, their values rendered. A header
    whose value is only placeholders that came out empty is left out."""
    headers = []
    for number, (name, value) in enumerate(pairs, 1):
        where = "entry %d" % number
        value_template = core.compile_template(value, "auth_request_headers", roots=roots,
                                               no_state=core.SIGN_IN_NO_STATE)
        text = core._header_value(
            core.render_template(value_template, context, "auth_request_headers",
                                 where + ": the value"), where, "auth_request_headers")
        if text == "" and value_template.has_placeholders:
            continue
        headers.append((name, text))
    return headers


def build_login_request(auth, password, resolver):
    """The sign-in POST. ``resolver`` serves ``${secret:...}``."""
    context = {"username": auth.username, "password": password, "secret": resolver}
    body = core.render_template(auth.body_template, context, "login_body")
    if len(body) > core.MAX_BODY_LENGTH:
        raise core.SettingError("login_body", "must be at most %d characters after replacement"
                                % core.MAX_BODY_LENGTH)
    headers = _render_headers(auth.login_headers, context, LOGIN_ROOTS)
    present = {name.lower() for name, _ in headers}
    if "content-type" not in present:
        headers.append(("Content-Type", "application/json" if body.lstrip()[:1] in ("{", "[")
                        else "application/x-www-form-urlencoded"))
    if "user-agent" not in present:
        headers.append(("User-Agent", core.USER_AGENT))
    if "accept" not in present:
        headers.append(("Accept", core.DEFAULT_ACCEPT))
    return core.PreparedRequest("POST", auth.login_url, headers, body.encode("utf-8"))


# ------------------------------------------------------------------ oauth

def client_credential(client_id, secret):
    """The credential of HTTP Basic client authentication (RFC 6749, section 2.3.1): the id and
    the secret each form-urlencoded, joined with ':', then base64. It is as secret as the secret."""
    try:
        pair = "%s:%s" % (urllib.parse.quote_plus(client_id), urllib.parse.quote_plus(secret))
    except UnicodeEncodeError:
        # A secret read from the store can hold what JSON allowed and UTF-8 cannot.
        raise core.SettingError("client_secret", "holds a character that cannot be sent (an "
                                                 "unpaired surrogate)") from None
    return base64.b64encode(pair.encode("ascii")).decode("ascii")


def _render_fields(pairs, setting, resolver, reserved):
    """``[(name, value)]`` of a form with every placeholder replaced; a field
    whose name comes out empty is left out. A name that comes out as one of
    ``reserved`` is refused, as a typed one is when the account is saved."""
    context = {"secret": resolver}
    fields = []
    for number, (name, value) in enumerate(pairs, 1):
        parts = []
        for text, what in ((name, "the name"), (value, "the value")):
            where = "entry %d: %s" % (number, what)
            parsed = core.compile_template(text, setting, where, roots=OAUTH_ROOTS,
                                           no_state=core.SIGN_IN_NO_STATE)
            parts.append(core.render_template(parsed, context, setting, where))
        if parts[0] in reserved:
            # The client credentials of HTTP Basic are added too, but not as form fields.
            where = (" to the Authorization header"
                     if reserved[parts[0]] in (ID_IN_HEADER, SECRET_IN_HEADER) else "")
            raise core.SettingError(setting, "entry %d: the name comes out as %s, which the app "
                                             "adds itself%s; change it" % (number, parts[0], where))
        if parts[0]:
            fields.append((parts[0], parts[1]))
    return fields


def _oauth_request(auth, url, fields, setting, client_secret, resolver):
    context = {"secret": resolver}
    try:
        body = urllib.parse.urlencode(fields).encode("ascii")
    except UnicodeEncodeError:
        # A secret read from the store can hold what JSON allowed and UTF-8 cannot.
        raise core.SettingError(setting, "holds a character that cannot be sent (an unpaired "
                                         "surrogate)") from None
    if len(body) > core.MAX_BODY_LENGTH:
        raise core.SettingError(setting, "must be at most %d characters after replacement"
                                % core.MAX_BODY_LENGTH)
    headers = _render_headers(auth.login_headers, context, OAUTH_ROOTS)
    present = {name.lower() for name, _ in headers}
    if auth.client_authentication == "basic":
        headers.append(("Authorization", "Basic " + client_credential(auth.client_id,
                                                                      client_secret)))
    if "content-type" not in present:
        headers.append(("Content-Type", "application/x-www-form-urlencoded"))
    if "user-agent" not in present:
        headers.append(("User-Agent", core.USER_AGENT))
    if "accept" not in present:
        headers.append(("Accept", core.DEFAULT_ACCEPT))
    return core.PreparedRequest("POST", url, headers, body)


def build_token_request(auth, client_secret, resolver):
    """The token POST: the account's parameters, form-urlencoded, and the client secret: under the
    account's field name after them, or with the client id in the Authorization header."""
    reserved = _added_names(auth.client_authentication, auth.client_secret_param)
    fields = _render_fields(auth.token_params, "auth_request_params", resolver, reserved)
    if auth.client_authentication == "post":
        fields.append((auth.client_secret_param, client_secret))
    return _oauth_request(auth, auth.login_url, fields, "auth_request_params", client_secret,
                          resolver)


def build_refresh_request(auth, client_secret, refresh_token, resolver):
    """The refresh POST: the account's refresh parameters, the refresh token and
    the client secret (RFC 6749, section 6: a confidential client signs in on a
    refresh as it does for a token)."""
    reserved = _added_names(auth.client_authentication, auth.client_secret_param)
    reserved[REFRESH_FIELD] = ADDED_BY_APP
    fields = _render_fields(auth.refresh_params, "refresh_grant_params", resolver, reserved)
    fields.append((REFRESH_FIELD, refresh_token))
    if auth.client_authentication == "post":
        fields.append((auth.client_secret_param, client_secret))
    return _oauth_request(auth, auth.refresh_url or auth.login_url, fields,
                          "refresh_grant_params", client_secret, resolver)


def _oauth_value(value, setting):
    """A token from an answer: text a header and a form can carry."""
    if not isinstance(value, str):
        raise AuthError("%s: not found in the token response, or not text" % setting)
    if not value:
        raise AuthError("%s: the token response holds an empty value" % setting)
    if len(value) > MAX_TOKEN_LENGTH:
        raise AuthError("%s: the token response holds a value longer than %d characters"
                        % (setting, MAX_TOKEN_LENGTH))
    if any(ord(c) > 126 or ord(c) < 32 for c in value):
        raise AuthError("%s: the token response holds a character a header cannot carry"
                        % setting)
    return value


def parse_oauth_answer(auth, response):
    """``(access_token, refresh_token | None)`` of a token or refresh answer.
    Raises ``AuthError`` with fixed text naming the setting, never a value."""
    try:
        data = json.loads(response.body.decode(core._charset(response.content_type)))
    except (ValueError, RecursionError, UnicodeError, LookupError):
        raise AuthError("the token response is not JSON")
    if not isinstance(data, dict):
        raise AuthError("the token response is not a JSON object")
    access = _oauth_value(template.lookup(data, auth.token_attribute.split(".")),
                          "token_attribute")
    refresh = template.lookup(data, auth.refresh_token_field.split("."))
    if refresh is not None:
        refresh = _oauth_value(refresh, "refresh_token_field")
    return access, refresh


INVALID_CLIENT_BASIC = ("check the client secret and the Client ID of the account %(a)s, and whether "
                        "the server wants client_authentication = post")
# What a refusal's OAuth error code says to check: the codes of RFC 6749 section 5.2 and
# RFC 6750's invalid_token. Anything else the server sent is not repeated.
OAUTH_REFUSALS = {
    # The client credentials were refused: where they are kept differs with how they are sent, and
    # a server that takes only the other way of sending them answers the same.
    "invalid_client": "check the client secret of the account %(a)s and the client id in its "
                      "token request parameters, and whether the server wants "
                      "client_authentication = basic",
    "invalid_grant": "the grant was refused; check the token request parameters of the account "
                     "%(a)s",
    "unauthorized_client": "the client may not use this grant; check the token request "
                           "parameters of the account %(a)s",
    "invalid_scope": "check the scope in the token request parameters of the account %(a)s",
    "invalid_request": "check the token request parameters of the account %(a)s",
    "unsupported_grant_type": "check grant_type in the token request parameters of the account "
                              "%(a)s",
    "access_denied": "the client is not allowed to get this token; check the account %(a)s",
    "invalid_token": "the server did not accept the token; check the account %(a)s",
}


# Added to the warning only for a stored token the server calls invalid_grant (RFC 6749: the
# refresh token itself is bad). invalid_client and unauthorized_client point at the client id or
# secret, where deleting the token would not help. "If it comes back": with rotation on, a token
# the server returns may already have replaced the refused one.
STORED_TOKEN_ADVICE = ("; if this warning comes back, edit the account and press Delete under "
                       "Refresh token and save, or enter a new one")


def oauth_code(exc):
    """The OAuth ``error`` of a refused answer when it is one of the fixed list,
    else ``""``. ``error_description`` is never read."""
    try:
        data = json.loads(exc.body[:MAX_TOKEN_ERROR_BYTES].decode("utf-8")) if exc.body else None
    except (ValueError, RecursionError, UnicodeError):
        return ""
    code = data.get("error") if isinstance(data, dict) else None
    return code if isinstance(code, str) and code in OAUTH_REFUSALS else ""


def oauth_refusal(exc, account, refresh, client_authentication="post"):
    """The run's message for a token or refresh request that failed: the status
    and, for a refusal (400, 401, 403) with a code from the fixed list, what to check."""
    what = "refresh" if refresh else "token"
    code = oauth_code(exc) if exc.status in (400, 401, 403) else ""
    if code:
        advice = OAUTH_REFUSALS[code]
        if code == "invalid_client" and client_authentication == "basic":
            advice = INVALID_CLIENT_BASIC
        return ("the %s request was refused (HTTP %d, %s); %s%s"
                % (what, exc.status, code, advice % {"a": account}, core.retry_suffix(exc)))
    return "the %s request failed: the server answered HTTP %d%s" % (what, exc.status,
                                                                     core.retry_suffix(exc))


def authorization_value(auth, token, resolver):
    """The value of the header that carries the token (authorize_expression)."""
    text = core.render_template(auth.authorize_template, {"token": token, "secret": resolver},
                                "authorize_expression")
    return core._header_value(text, "the header value", "authorize_expression")


def check_api_token(auth, text, resolver):
    """The API token of a token account as it is sent: ``text`` without the blank
    space around it (a pasted value usually ends in a line break). Raises
    ``core.SettingError`` naming ``api_token``, never the value, for one that
    cannot be used. What a header can carry is checked on the header value as
    authorize_expression renders it, not on the raw token."""
    token = text.strip()
    if not token:
        raise core.SettingError("api_token", "is blank; paste the token")
    if "\x00" in token or any("\ud800" <= c <= "\udfff" for c in token):
        raise core.SettingError("api_token", "holds a character that cannot be stored (a NUL or "
                                             "an unpaired surrogate); copy the token again")
    if auth.token_location != "header":
        return token
    try:
        value = core.render_template(auth.authorize_template,
                                     {"token": token, "secret": resolver},
                                     "authorize_expression").strip()
    except core.SettingError:
        raise core.SettingError("api_token", "cannot be used in the header value; check "
                                             "authorize_expression") from None
    if len(value) > core.MAX_VALUE_LENGTH:
        raise core.SettingError("api_token", "is too long for a header: with authorize_expression "
                                             "it comes to more than %d characters"
                                             % core.MAX_VALUE_LENGTH)
    if any(ord(c) > 126 or (ord(c) < 32 and c != "\t") for c in value):
        raise core.SettingError("api_token", "holds a character a header cannot carry (a line "
                                             "break, a control character or a non-ASCII "
                                             "character); copy the token again")
    return token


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
    except (UnicodeError, LookupError):  # undefined raises the base class, as in core.decode_body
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
    injected. ``write_secret(name, value)`` saves a rotated refresh token (it may
    raise ``SecretStoreError``); ``report(level, text)`` receives the lines a run
    says about its token (the caller adds the collector's name), never a value.
    """

    def __init__(self, auth, account, read_secret, send, redactor, clock=time.monotonic,
                 wall=time.time, write_secret=None, report=None):
        self.auth = auth
        self.type = auth.type
        self.account = account
        self._read = read_secret
        self._send = send
        self._redactor = redactor
        self._secrets = {}
        self._token = ""
        self._header_value = ""
        self._hmac_key = b""
        self._clock = clock
        self._wall = wall
        self._renew_at = None
        self._write = write_secret
        self._report = report or (lambda level, text: None)
        # The refresh token this run holds: the stored one, then whatever the
        # server last returned.
        self._refresh_token = None
        self.resolver = SecretResolver(self._resolve, redactor.add)

    # secrets ---------------------------------------------------------
    def _resolve(self, name):
        """For ``${secret:<name>}``: read once per run, then cached."""
        # The second line of defence: the settings are refused before a run sends anything.
        reserved = RESERVED_SECRETS.get(self.type, {})
        if name in reserved:
            raise AuthError(reserved[name])
        return self._named(name)

    def _named(self, name):
        if name not in self._secrets:
            try:
                value = self._read(name)
            except SecretStoreError as exc:
                raise SecretStoreError(exc.status, self.account) from None
            if not isinstance(value, str):
                raise SecretMissing(self.account, name)
            self._check_sendable(name, value)
            self._redactor.add(value)
            self._secrets[name] = value
        return self._secrets[name]

    def _check_sendable(self, name, value):
        """Refuse a stored secret UTF-8 cannot carry, naming it: the endpoint refuses one, but the
        store can be edited by other means, and the redactor and every request would fail on it."""
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise AuthError("the secret %s of the account %s holds a character that cannot be sent "
                            "(an unpaired surrogate); set it again on the account"
                            % (name, self.account)) from None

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
            lines = _pem_lines(pem)
            for part in [pem, pem.strip()] + lines + ["".join(lines)]:
                self._redactor.add(part, respelled=False)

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

    # oauth -----------------------------------------------------------
    def _stored_refresh_token(self):
        """The refresh token in storage/passwords, or None. Read each time it is
        needed at the start of a run, so one another collector saved is used."""
        try:
            value = self._read("refresh_token")
        except SecretStoreError as exc:
            raise SecretStoreError(exc.status, self.account) from None
        if not isinstance(value, str) or not value.strip():
            return None
        self._check_sendable("refresh_token", value)
        self._redactor.add(value)
        return value

    def _oauth_send(self, request, setting):
        """The answer to a token or refresh request. A refusal is raised as
        ``HTTPStatusError`` for the caller to judge; every other failure ends the run."""
        what = "refresh" if setting == "refresh_url" else "token"
        try:
            return self._send(request, setting, MAX_TOKEN_RESPONSE_BYTES,
                              error_cap=MAX_TOKEN_ERROR_BYTES)
        except core.ResponseTooLarge:
            raise AuthError("the %s response is larger than 64 KiB" % what)
        except core.RedirectRefused:
            raise AuthError("the %s request was redirected, and a redirect of a token request "
                            "is not followed" % what)
        except (core.SettingError, AuthError, core.HTTPStatusError):
            raise
        except Exception as exc:  # noqa: BLE001 - mapped to fixed text, never str(exc)
            raise AuthError("the %s request failed: %s" % (what, core.describe_error(exc)))

    def _oauth_obtain(self, refresh_token, stored):
        """Get an access token: with ``refresh_token`` when there is one, and when the
        server refuses it (400, 401 or 403) with the token request, once. Returns
        how it was got. A timeout, a 5xx or an unusable answer ends the run: the
        token request would most likely fail the same way."""
        secret = self._named("client_secret")
        if self.auth.client_authentication == "basic":
            # Before a request is built: a server or a proxy may echo the header, and base64
            # hides nothing. Without the word Basic, which is no secret.
            self._redactor.add(client_credential(self.auth.client_id, secret))
        answer = None
        how = "with the refresh token"
        if refresh_token is not None:
            request = build_refresh_request(self.auth, secret, refresh_token, self.resolver)
            try:
                answer = self._oauth_send(request, "refresh_url")
            except core.HTTPStatusError as exc:
                if exc.status not in (400, 401, 403):
                    raise AuthError(oauth_refusal(exc, self.account, True,
                                                  self.auth.client_authentication))
                code = oauth_code(exc)
                # Not tried again this run: a token that was refused is not worth a second ask.
                self._refresh_token = None
                self._report(logging.WARNING, "the %srefresh token of the account %s was refused "
                                              "(HTTP %d%s); getting a token with "
                                              "auth_request_params instead%s"
                             % ("stored " if stored else "", self.account, exc.status,
                                ", " + code if code else "",
                                STORED_TOKEN_ADVICE if stored and code == "invalid_grant" else ""))
        if answer is None:
            how = "with auth_request_params"
            request = build_token_request(self.auth, secret, self.resolver)
            try:
                answer = self._oauth_send(request, "login_url")
            except core.HTTPStatusError as exc:
                raise AuthError(oauth_refusal(exc, self.account, False,
                                              self.auth.client_authentication))
        access, refresh = parse_oauth_answer(self.auth, answer)
        # Before anything is logged or sent with them.
        self._redactor.add(access)
        if refresh is not None:
            self._redactor.add(refresh)
        self._token = access
        self._set_header(authorization_value(self.auth, access, self.resolver))
        if refresh is not None:
            self._keep_refresh_token(refresh)
        return how

    def _keep_refresh_token(self, new):
        changed = new != self._refresh_token
        self._refresh_token = new
        if not (changed and self.auth.rotate):
            return
        try:
            if self._write is None:
                raise SecretStoreError(0)
            self._write("refresh_token", new)
        except SecretStoreError as exc:
            # Only a refusal says what the session lacks: a 5xx or a dropped connection does not.
            needs = ("; the session the input runs with needs %s" % WRITE_ACCESS
                     if exc.status in (401, 403) else "")
            self._report(logging.ERROR, "the new refresh token of the account %s could not be "
                                        "saved to storage/passwords%s%s; this run carries on "
                                        "with the new token"
                         % (self.account, " (HTTP %d)" % exc.status if exc.status else "", needs))
        else:
            self._report(logging.INFO, "saved the new refresh token of the account %s"
                         % self.account)

    def _token_start(self):
        # Read at the start of a run and again after a 401, so a rotated token is picked up;
        # nothing is sent. Checked again: the store can be edited after the account was saved.
        self._secrets.pop("api_token", None)
        stored = self._named("api_token")
        in_header = self.auth.token_location == "header"
        if in_header:
            # With a harmless token first: a fault left over is authorize_expression's or a
            # named secret's, and blaming the token would send the admin to the wrong place.
            try:
                # Not self.resolver: the sample's encodings ("1" as "MQ==") are no secret's.
                authorization_value(self.auth, core.SAMPLE_VALUE, self._resolve)
            except core.SettingError as exc:
                raise AuthError("the header of the account %s cannot be sent: %s; check "
                                "authorize_expression and the secrets it uses"
                                % (self.account, exc)) from None
        try:
            token = check_api_token(self.auth, stored, self.resolver)
        except core.SettingError as exc:
            raise AuthError("the API token of the account %s cannot be used: it %s; set it again "
                            "on the account" % (self.account, exc.message)) from None
        self._token = token
        self._redactor.add(token)
        # Its base64 form (an API may echo ${token|base64}) is registered by add.
        if in_header:
            value = authorization_value(self.auth, token, self.resolver)
            # The credential without its scheme word, as for basic. Only when that word is typed
            # before the first placeholder: in "${token} json" the rest is plain text, and
            # masking it would blank the word json in every event.
            if " " in self.auth.authorize_template.literal_prefix().lstrip():
                self._redactor.add(value.partition(" ")[2])
            self._set_header(value)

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
        elif self.type == "token":
            self._token_start()
        elif self.type == "hmac":
            # Read at the start of a run and again after a 401, so a rotated key is picked
            # up; nothing is sent.
            self._secrets.pop("hmac_key", None)
            self._hmac_key = self._decoded_hmac_key()
        elif self.type == "oauth":
            self._refresh_token = self._stored_refresh_token()
            self._oauth_obtain(self._refresh_token, True)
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

    def _decoded_hmac_key(self):
        stored = self._named("hmac_key")
        # A key edited in the store may carry whitespace that an echo of it would not.
        self._redactor.add(stored.strip())
        try:
            key = decode_hmac_key(self.auth.hmac_key_encoding, stored)
        except core.SettingError as exc:
            raise AuthError("the HMAC key of the account %s cannot be used: it %s"
                            % (self.account, exc.message)) from None
        if self.auth.hmac_key_encoding != "text":
            # The bytes are the secret, however an answer writes them: masking only the
            # stored spelling would index the same key in another one.
            for form in (key.hex(), key.hex().upper(), base64.b64encode(key).decode("ascii")):
                self._redactor.add(form)
            try:
                self._redactor.add(key.decode("utf-8"))
            except UnicodeDecodeError:
                pass  # not text, so there is no text form to mask
        return key

    def _set_header(self, value):
        self._header_value = value
        self._redactor.add(value)

    def reauthenticate(self):
        """Sign in again. A basic credential and an API token are read again, so
        one changed since the run began is picked up."""
        self._secrets.pop("password", None)
        self._secrets.pop("service_account_key", None)
        if self.type == "oauth":
            # The client secret is read again, so one changed since the run began is used.
            self._secrets.pop("client_secret", None)
            how = self._oauth_obtain(self._refresh_token, False)
            self._report(logging.INFO, "a request was answered HTTP 401; got a new token (%s) "
                                       "and retried it once" % how)
            return
        self.start()

    # use -------------------------------------------------------------
    def context(self):
        """The values ``${token}`` and ``${secret:...}`` render from."""
        return {"token": self._token, "secret": self.resolver}

    def sign(self, prepared):
        """``prepared`` signed for this attempt: a new timestamp and nonce each time it is
        called, so every page and every retry carries a signature of its own. Other account
        types return it as it is."""
        if self.type != "hmac":
            return prepared
        return sign_request(self.auth, prepared, self._hmac_key, int(self._wall()),
                            secrets.token_hex(16), self.resolver)

    def rejection(self):
        """What a second 401 is reported as."""
        if self.type == "hmac":
            return AuthRejected(
                "the server answered HTTP 401 again after signing the request again; check the "
                "HMAC key of the account %s, its hmac_key_encoding and hmac_string_to_sign, and "
                "this host's clock" % self.account)
        return AuthRejected()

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
                raise session.rejection()
            session.reauthenticate()
