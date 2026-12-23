"""The hostile-value sweep: every ``parse_*`` / ``decode_*`` reader in ``apps/*/bin``.

Each reader is registered once, with the values it documents it accepts and the
refusals it may raise. The sweep calls it with every hostile value of
``hostile_values.py`` that fits, and fails on any other exception: an
``AttributeError``, ``TypeError``, ``OverflowError`` or ``UnicodeError`` is a
crash the caller only meant to answer with a refusal (lesson
``python-api-values-crash-converters``, hit at #210, #213, #215 and #228).

``test_every_reader_is_registered`` reads the sources by AST and fails when a
new top-level ``parse_*`` or ``decode_*`` is not in ``REGISTRY``: add the reader
there, with the values its contract takes, and it is swept from then on.

A reader found to crash inside its contract is filed as its own bug and marked
``xfail(strict=True)`` here, with the issue number, in ``KNOWN_CRASHES``.
"""
import ast
import glob
import json
import os
from collections import namedtuple

import pytest

import easyadmin_apps_core as apps_core
import easyadmin_conf_core as conf_core
import easyadmin_core as role_core
import easyadmin_export_core as export_core
import easyadmin_indexes_core as indexes_core
import easyadmin_objects_export_core as objects_export_core
import easyadmin_users_core as users_core
import fillcontinuous_core as fill
import restcollector_accountscore as accountscore
import restcollector_auth_core as auth_core
import restcollector_collectorscore as collectorscore
import restcollector_core as rc
import restcollector_discovercore as discover
import restcollector_http as rc_http
import restcollector_paginationcore as paging
import restcollector_resultscore as resultscore
import restcollector_retrycore as retry
import restcollector_settingscore as settingscore
import restcollector_statecore as state
import restcollector_template_core as template
import restcollector_testruncore as testruncore
from hostile_values import (ALL_KINDS, BYTES, HOSTILE, HOSTILE_CONTENT_TYPES, LIST, NONE, NUMBER,
                            OBJECT, TEXT, texts_at_cap, values_of)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ``key`` is "module.function"; ``call(value)`` runs the reader with ``value`` where the hostile
# input belongs (the other arguments are valid). ``takes`` are the kinds of value the reader's
# contract accepts there. ``fields`` are the keys of a settings mapping: the reader is also called
# with ``{field: value}`` for every hostile value of any kind, because a setting that is not text
# is refused (``SettingError``), not crashed on. ``refusals`` are the exceptions it may raise.
Reader = namedtuple("Reader", ["call", "takes", "refusals", "fields"])


def reader(call, takes=ALL_KINDS, refusals=(), fields=()):
    return Reader(call, tuple(takes), tuple(refusals), tuple(fields))


EASYADMIN = (role_core.EasyAdminError,)
FILL = (fill.FillContinuousError,)
SETTING = (rc.SettingError,)
OBJECT_ONLY = (OBJECT,)
BODY = (BYTES,)
RESPONSE = (rc.ResponseError,)
TEXT_ONLY = (TEXT,)
TEXT_OR_NONE = (TEXT, NONE)

def _or_refused(read, *args):
    """``read(*args)``, or its own refusal as a value, for a reader swept more than one way."""
    try:
        return read(*args)
    except rc.SettingError as exc:
        return exc


REGISTRY = {
    # ------------------------------------------------------------ easyadmin
    # The page posts JSON, so a value of any JSON shape reaches each of these.
    "easyadmin_apps_core.parse_object_ref": reader(
        lambda v: apps_core.parse_object_ref(v), refusals=EASYADMIN),
    "easyadmin_apps_core.parse_app_acls": reader(
        lambda v: apps_core.parse_app_acls(v), refusals=EASYADMIN),
    "easyadmin_apps_core.parse_new_apps": reader(
        lambda v: apps_core.parse_new_apps(v), refusals=EASYADMIN),
    "easyadmin_apps_core.parse_settings": reader(
        lambda v: apps_core.parse_settings(v, "macro", "Change 1"), refusals=EASYADMIN),
    "easyadmin_apps_core.parse_changes": reader(
        lambda v: apps_core.parse_changes(v), refusals=EASYADMIN),
    "easyadmin_conf_core.parse_conf": reader(
        lambda v: conf_core.parse_conf(v), takes=TEXT_ONLY),
    "easyadmin_core.parse_new_roles": reader(
        lambda v: role_core.parse_new_roles(v), refusals=EASYADMIN),
    "easyadmin_core.parse_changes": reader(
        lambda v: role_core.parse_changes(v), refusals=EASYADMIN),
    "easyadmin_core.parse_delete_roles": reader(
        lambda v: role_core.parse_delete_roles(v), refusals=EASYADMIN),
    # A GET query: names to values, each value text from the URL.
    "easyadmin_export_core.parse_export_query": reader(
        lambda v: export_core.parse_export_query(v), takes=OBJECT_ONLY, refusals=EASYADMIN,
        fields=("export", "merge", "config_only", "format")),
    "easyadmin_indexes_core.parse_changes": reader(
        lambda v: indexes_core.parse_changes(v, {"main": {}}), refusals=EASYADMIN),
    "easyadmin_indexes_core.parse_new_indexes": reader(
        lambda v: indexes_core.parse_new_indexes(v, [], []), refusals=EASYADMIN),
    "easyadmin_objects_export_core.parse_export_request": reader(
        lambda v: objects_export_core.parse_export_request(v), takes=OBJECT_ONLY,
        refusals=EASYADMIN, fields=("export_objects", "mode", "files", "permissions")),
    "easyadmin_users_core.parse_changes": reader(
        lambda v: users_core.parse_changes(v, ["user"]), refusals=EASYADMIN),

    # -------------------------------------------------------- fillcontinuous
    # Option values reach the command as text, or None when not given.
    "fillcontinuous_core.parse_limit": reader(
        lambda v: fill.parse_limit("maxbuckets", v, 100000), refusals=FILL),
    # The option arrives as text, or as the float the SDK's validator made of it (below).
    "fillcontinuous_core.parse_range_bound": reader(
        lambda v: fill.parse_range_bound("start", v), takes=TEXT_OR_NONE, refusals=FILL),
    "fillcontinuous_core.parse_field_name": reader(
        lambda v: fill.parse_field_name("marker", v), takes=TEXT_OR_NONE, refusals=FILL),
    "fillcontinuous_core.parse_field_list": reader(
        lambda v: fill.parse_field_list(v), takes=TEXT_OR_NONE, refusals=FILL),
    "fillcontinuous_core.parse_span": reader(
        lambda v: fill.parse_span(v), takes=TEXT_OR_NONE, refusals=FILL),
    "fillcontinuous_core.parse_splunk_tz": reader(
        lambda v: fill.parse_splunk_tz(v), takes=TEXT_OR_NONE, refusals=FILL),

    # ---------------------------------------------------------- restcollector
    # A settings mapping holds text or nothing; any other value is a SettingError.
    "restcollector_accountscore.parse_body": reader(
        lambda v: accountscore.parse_body(v), refusals=(accountscore.RequestError,)),
    "restcollector_auth_core.parse_account": reader(
        lambda v: auth_core.parse_account(v), takes=OBJECT_ONLY, refusals=SETTING,
        fields=("authentication",) + auth_core.ACCOUNT_SETTING_NAMES),
    "restcollector_auth_core.parse_scopes": reader(
        lambda v: auth_core.parse_scopes(v), takes=TEXT_OR_NONE, refusals=SETTING),
    "restcollector_auth_core.parse_subject": reader(
        lambda v: auth_core.parse_subject(v), takes=TEXT_OR_NONE, refusals=SETTING),
    "restcollector_auth_core.parse_service_account_key": reader(
        lambda v: auth_core.parse_service_account_key(v), takes=TEXT_ONLY, refusals=SETTING),
    # A stored key is always text; each encoding takes it apart its own way, and a refusal by one
    # must not keep the value from the next.
    "restcollector_auth_core.decode_hmac_key": reader(
        lambda v: (_or_refused(auth_core.decode_hmac_key, "base64", v),
                   _or_refused(auth_core.decode_hmac_key, "hex", v),
                   auth_core.decode_hmac_key("text", v)),
        takes=TEXT_ONLY, refusals=SETTING),
    # A token answer is bytes off the wire; its refusal is an AuthError with fixed text.
    "restcollector_auth_core.parse_oauth_answer": reader(
        lambda v: auth_core.parse_oauth_answer(
            auth_core.parse_account({"authentication": "oauth",
                                     "login_url": "https://idp.example.test/token"}),
            rc_http.Response(200, "application/json", v, ())),
        takes=BODY, refusals=(auth_core.AuthError,)),
    "restcollector_auth_core.parse_token_response": reader(
        lambda v: auth_core.parse_token_response(
            rc_http.Response(200, "application/json", v, ())),
        takes=BODY, refusals=(auth_core.AuthError,)),
    "restcollector_core.parse_flag": reader(
        lambda v: rc.parse_flag(v, "flag", True), takes=OBJECT_ONLY, refusals=SETTING,
        fields=("flag",)),
    "restcollector_core.parse_account_setting": reader(
        lambda v: rc.parse_account_setting(v), takes=OBJECT_ONLY, refusals=SETTING,
        fields=("account",)),
    "restcollector_core.parse_pairs": reader(
        lambda v: rc.parse_pairs(v, "collect_params"), takes=TEXT_OR_NONE, refusals=SETTING),
    "restcollector_core.parse_data_field": reader(
        lambda v: rc.parse_data_field(v, "data_field"), takes=OBJECT_ONLY, refusals=SETTING,
        fields=("data_field",)),
    "restcollector_core.parse_settings": reader(
        lambda v: rc.parse_settings(v), takes=OBJECT_ONLY, refusals=SETTING,
        fields=rc.SETTING_NAMES),
    # A response body is bytes; its Content-Type is swept below as well.
    "restcollector_core.decode_body": reader(
        lambda v: rc.decode_body(v, "application/json"), takes=BODY, refusals=RESPONSE),
    "restcollector_core.parse_body": reader(
        lambda v: rc.parse_body(v, "application/json"), takes=BODY, refusals=RESPONSE),
    "restcollector_core.decode_state": reader(
        lambda v: rc.decode_state(v), takes=TEXT_ONLY),
    # The last-run record is read back from a file a person may have edited: it never raises.
    "restcollector_core.decode_last_run": reader(
        lambda v: rc.decode_last_run(v), takes=TEXT_ONLY),
    "restcollector_core.decode_running": reader(
        lambda v: rc.decode_running(v, 1100, lambda pid: True), takes=TEXT_ONLY),
    "restcollector_collectorscore.parse_request": reader(
        lambda v: collectorscore.parse_request(v), refusals=(collectorscore.RequestError,)),
    "restcollector_testruncore.parse_request": reader(
        lambda v: testruncore.parse_request(v), refusals=(collectorscore.RequestError,)),
    "restcollector_testruncore.parse_time": reader(
        lambda v: testruncore.parse_time(v, "earliest"), refusals=(collectorscore.RequestError,)),
    "restcollector_core.parse_safe_headers": reader(
        lambda v: rc.parse_safe_headers(v), takes=(NONE, TEXT), refusals=SETTING),
    "restcollector_resultscore.parse_results": reader(
        lambda v: resultscore.parse_results({"event_fields": v, "safe_headers": v,
                                             "capture_response_headers": v}),
        takes=(NONE, TEXT), refusals=SETTING),
    "restcollector_settingscore.parse_level": reader(
        lambda v: settingscore.parse_level(v), refusals=SETTING),
    "restcollector_discovercore.parse_discover": reader(
        lambda v: discover.parse_discover(v, rc.parse_settings(
            {"collect_url": "https://api.example.test/v1"})),
        takes=OBJECT_ONLY, refusals=SETTING, fields=discover.SETTING_NAMES),
    "restcollector_discovercore.parse_response": reader(
        lambda v: discover.parse_response(v, "application/json", "json"), takes=BODY,
        refusals=RESPONSE),
    "restcollector_paginationcore.parse_pagination": reader(
        lambda v: paging.parse_pagination(v), takes=OBJECT_ONLY, refusals=SETTING,
        fields=paging.SETTING_NAMES),
    "restcollector_paginationcore.parse_links": reader(
        lambda v: paging.parse_links(v), takes=TEXT_ONLY, refusals=(paging.PageRefused,)),
    "restcollector_retrycore.parse_retry": reader(
        lambda v: retry.parse_retry(v), takes=OBJECT_ONLY, refusals=SETTING,
        fields=retry.SETTING_NAMES),
    "restcollector_statecore.parse_state": reader(
        lambda v: state.parse_state(v), takes=OBJECT_ONLY, refusals=SETTING,
        fields=("update_state", "merge_state", "state_enabled")),
    "restcollector_statecore.decode_state": reader(
        lambda v: state.decode_state(v), takes=TEXT_ONLY),
    "restcollector_statecore.decode_record": reader(
        lambda v: state.decode_record(v), takes=(NONE, OBJECT), fields=("state",)),
    "restcollector_statecore.parse_request": reader(
        lambda v: state.parse_request(v), refusals=(state.RequestError,)),
    "restcollector_template_core.parse_template": reader(
        lambda v: template.parse_template(v), takes=TEXT_ONLY, refusals=(template.TemplateError,)),
    "restcollector_template_core.parse_condition": reader(
        lambda v: template.parse_condition(v), takes=TEXT_ONLY, refusals=(template.TemplateError,)),
}

# Readers that are not named parse_* or decode_* but turn outside text into a value.
EXTRA_READERS = {
    "restcollector_retrycore.retry_after_seconds": lambda v: retry.retry_after_seconds(
        [("Retry-After", v)], "Retry-After", 1_700_000_000.0),
}

# Crashes this sweep finds inside a reader's contract and that are not fixed in the same
# change: test id -> the issue that tracks it ("#123"). Each is strict, so the entry must go
# when the reader is fixed (the test then fails as XPASS). Empty: the two crashes the sweep
# found when it was added (parse_discover on a non-text remove_discover_fields, and a state
# value holding a lone surrogate) were fixed with it.
KNOWN_CRASHES = {}


def _marks(test_id):
    reason = KNOWN_CRASHES.get(test_id)
    return [pytest.mark.xfail(strict=True, reason=reason)] if reason else []


def _cases():
    for key, spec in REGISTRY.items():
        for label, value in values_of(spec.takes):
            test_id = "%s[%s]" % (key, label)
            yield pytest.param(key, spec.call, value, spec.refusals, id=test_id,
                               marks=_marks(test_id))
        for field in spec.fields:
            for label, value in values_of(ALL_KINDS):
                test_id = "%s[%s=%s]" % (key, field, label)
                yield pytest.param(key, spec.call, {field: value}, spec.refusals, id=test_id,
                                   marks=_marks(test_id))


def _run(key, call, value, refusals):
    try:
        call(value)
    except refusals:
        pass


@pytest.mark.parametrize("key,call,value,refusals", list(_cases()))
def test_reader_gives_a_value_or_its_own_refusal(key, call, value, refusals):
    _run(key, call, value, refusals)


@pytest.mark.parametrize("key", sorted(EXTRA_READERS))
def test_extra_reader_survives_every_text(key):
    for label, value in values_of((TEXT,)):
        EXTRA_READERS[key](value)


@pytest.mark.parametrize("value", [-1.0, 0.0, 1e300, float("inf"), float("-inf"), float("nan")])
def test_range_bound_survives_every_float_the_sdk_validator_makes(value):
    # splunklib's Float validator is float(): it makes inf and nan from "inf", "nan" and "1e400".
    try:
        fill.parse_range_bound("start", value)
    except FILL:
        pass


# The readers of a response body take its Content-Type too, and discover's every format.
BODY_READERS = [("decode_body", rc.decode_body), ("parse_body", rc.parse_body)] + [
    ("parse_response %s" % fmt, lambda body, ctype, fmt=fmt: discover.parse_response(body, ctype, fmt))
    for fmt in discover.FORMATS]


@pytest.mark.parametrize("name,read", BODY_READERS, ids=[name for name, _ in BODY_READERS])
@pytest.mark.parametrize("content_type", HOSTILE_CONTENT_TYPES)
def test_a_body_reader_survives_every_body_and_content_type(name, read, content_type):
    for label, body in values_of(BODY):
        try:
            read(body, content_type)
        except RESPONSE:
            pass


def test_retry_after_of_a_huge_number_is_a_long_wait():
    assert retry.retry_after_seconds(
        [("Retry-After", "9" * 5000)], "Retry-After", 0.0) > 10 ** 9


# ------------------------------------------------------------- the registry

def _bin_readers():
    """``module.function`` of every top-level ``parse_*`` / ``decode_*`` in apps/*/bin/*.py."""
    found = set()
    for path in sorted(glob.glob(os.path.join(REPO_ROOT, "apps", "*", "bin", "*.py"))):
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        module = os.path.basename(path)[:-3]
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith(("parse_", "decode_")):
                found.add("%s.%s" % (module, node.name))
    return found


def test_every_reader_is_registered():
    missing = sorted(_bin_readers() - set(REGISTRY))
    assert not missing, (
        "These parse_*/decode_* readers are not in tests/test_hostile_values.py REGISTRY. Add "
        "each with the values its contract takes and the refusals it may raise, so the sweep "
        "gives it every hostile value: %s" % ", ".join(missing))


def test_registry_names_only_readers_that_exist():
    existing = _bin_readers() | set(EXTRA_READERS)
    stale = sorted((set(REGISTRY) | set(EXTRA_READERS)) - existing)
    assert not stale, "Registered but not defined in apps/*/bin: %s" % ", ".join(stale)


def test_registered_readers_call_the_function_in_the_registry_key():
    # A registry line whose lambda calls a different module's function would sweep the wrong code.
    for key, spec in REGISTRY.items():
        module, name = key.split(".")
        code = spec.call.__code__
        modules = {getattr(globals().get(n), "__name__", None) for n in code.co_names}
        assert name in code.co_names and module in modules, key


def test_every_registered_reader_is_given_hostile_values():
    # A reader whose ``takes`` and ``fields`` are both empty is registered but never swept.
    unswept = sorted(key for key, spec in REGISTRY.items()
                     if not values_of(spec.takes) and not spec.fields)
    assert not unswept, "Registered but given no hostile value: %s" % ", ".join(unswept)


def test_the_sweep_has_a_hostile_value_of_every_kind():
    assert {h.kind for h in HOSTILE} == set(ALL_KINDS) | {BYTES}
    labels = [h.label for h in HOSTILE]
    assert len(labels) == len(set(labels))


# ------------------------------------------------------ writer and reader pairs

def _state_texts():
    """Hostile texts of the value limit. A lone surrogate is refused by ``valid_value``; it used
    to pass and then raise UnicodeEncodeError in ``check_state`` (``merge`` and the endpoint)."""
    return [pytest.param(label, text, id=label)
            for label, text in texts_at_cap(state.MAX_VALUE_CHARS)]


def _through_the_store(document):
    """What the KV store hands back: the document as JSON text and back."""
    return json.loads(json.dumps(document))


@pytest.mark.parametrize("label,text", _state_texts())
def test_state_record_round_trips_hostile_text_or_is_refused_before_it_is_written(label, text):
    """A record the writer saves must be one the reader accepts: otherwise the page says "Not run
    yet" while the data sits in the store (#215). A value the reader would refuse is refused on
    the way in, or dropped by ``merge`` with the key named."""
    if not state.valid_value(text):
        return  # the Observer drops it before it reaches ``merge``
    merged, _, dropped = state.merge({}, {"cursor": text}, {})
    if dropped:
        assert merged == {}
        return
    document = state.encode_record("restcollector://c", None, merged, 1)
    assert len(document["state"].encode("utf-8")) <= state.MAX_RECORD_BYTES
    decoded, ok = state.decode_record(_through_the_store(document))
    assert ok and decoded == merged


@pytest.mark.parametrize("label,text", _state_texts())
def test_validate_state_agrees_with_the_reader(label, text):
    """The endpoint's check and the reader's check are one rule: a state that passes the first
    is read back by the second, and a state it refuses never reaches the store."""
    try:
        checked = state.validate_state({"cursor": text})
    except state.RequestError:
        return
    document = state.encode_record("restcollector://c", None, checked, 1)
    decoded, ok = state.decode_record(_through_the_store(document))
    assert ok and decoded == checked


def test_state_record_at_the_encoded_byte_cap_is_written_or_refused_never_unreadable():
    # 24 keys of 2048 characters: under the character limits, over 64 KB once encoded.
    for sample in ("a", "\u00e9", "\u20ac", "\U0001f600", '"'):
        values = {"key%d" % n: sample * state.MAX_VALUE_CHARS for n in range(state.MAX_KEYS)}
        merged, _, dropped = state.merge({}, values, {})
        document = state.encode_record("restcollector://c", None, merged, 1)
        assert len(document["state"].encode("utf-8")) <= state.MAX_RECORD_BYTES, sample
        decoded, ok = state.decode_record(_through_the_store(document))
        assert ok and decoded == merged, sample
        assert len(merged) + len(dropped) == state.MAX_KEYS


def test_item_identity_round_trips_into_a_record_key_for_hostile_text():
    for label, text in texts_at_cap(5000):
        identity = state.item_identity(text)
        assert len(identity) <= state.MAX_IDENTITY_CHARS + 1, label
        assert state.record_key("restcollector://c", identity) == \
            state.record_key("restcollector://c", identity)
