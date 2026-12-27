"""Half a surrogate pair in every way in (issue #384).

JSON can spell half a pair (``"\\ud800"``) and Python holds it, but UTF-8 has no bytes for it:
the first call that encodes it fails. Each value below is put in every collector setting, every
account setting and secret, the API's answers, a sign-in's answer, the saved state and the
collector's name; whole runs, test runs and saves must say what is wrong and lose no log line.

The setting and secret names are read from the code, so a new one is swept without editing this
file. A new one that no run here reads, or whose run cannot succeed without a sample value,
fails by name.
"""
import io
import json
import logging
import sys
import urllib.error

import pytest

import restcollector as rc  # first: it puts the app's lib, with splunklib, on the path
import restcollector_auth_core as auth
import restcollector_collectorscore as collectorscore
import restcollector_core as core
import restcollector_sa_testkeys as keys
import restcollector_schema as schema
import restcollector_testrun as testrun
from splunklib.modularinput.event_writer import EventWriter
from test_restcollector_collectorscore import Gateway, Statuses
from test_restcollector_input import NOW, STANZA, FakeTime, Reply, env  # noqa: F401 (a fixture)

# Built at run time: pytest cannot rewrite an assert that holds the character itself.
BAD = chr(0xD800)
MARKER = "MARKER-7f3a"
API = "https://api.example.test/records"
LOGIN = "https://idp.example.test/login"
# splunkd applies these to the events; no code of the input reads them.
APPLIED_BY_SPLUNK = {"index", "sourcetype", "host", "source"}
# A setting that a chosen type cannot do without, so that the runs for the other settings work.
SAMPLES = {"discover_items": '["a"]', "discover_result": '{"r":[{"id":"a"}]}',
           "discover_url": "https://api.example.test/things", "discover_verb": "GET",
           "collect_verb": "GET", "response_attribute": "next", "next_parameter": "cursor",
           "discover_response_attribute": "next", "discover_next_parameter": "cursor"}


class Api:
    """Answers any request: ``page`` for the API's host, ``token`` for any other (the sign-in)."""

    def __init__(self, page=None, token=None, headers=None, content_type="application/json",
                 status=200, token_headers=None, token_type="application/json"):
        self.page = page if page is not None else {"items": [{"id": 1, "epoch": 5}], "next": None}
        self.token = token if token is not None else {
            "access_token": "tok-12345", "refresh_token": "ref-12345", "token_type": "Bearer"}
        self.headers, self.content_type, self.status = headers, content_type, status
        self.token_headers, self.token_type = token_headers, token_type
        self.requests = 0

    def open(self, request, timeout=None):
        self.requests += 1
        assert self.requests <= 60, "the run does not stop asking"
        api = request.full_url.startswith("https://api.")
        body = self.page if api else self.token
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        reply = Reply(body, status=self.status if api else 200,
                      headers=self.headers if api else self.token_headers,
                      content_type=self.content_type if api else self.token_type)
        if reply.status >= 300:
            raise urllib.error.HTTPError(request.full_url, reply.status, "scripted", reply.headers,
                                         io.BytesIO(body))
        return reply


class Reads(dict):
    """A stanza or an account that remembers which settings were asked for."""

    def __init__(self, *args):
        super().__init__(*args)
        self.seen = set()

    def get(self, key, default=None):
        self.seen.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.seen.add(key)
        return super().__getitem__(key)


class KVStore:
    def __init__(self, document=None):
        self.document = document

    def find(self, key):
        return self.document

    def save(self, document):
        json.dumps(document).encode("ascii")  # as the SDK's batch_save sends it

    def delete(self, key):
        pass


class Tap(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class Outcome:
    def __init__(self, ok, message, said, reads, account_reads, secret_reads):
        self.ok, self.message, self.said = ok, message, said
        self.reads, self.account_reads, self.secret_reads = reads, account_reads, secret_reads


def run(env, params=None, api=None, account=None, secrets=None, store=None, test=False,
        stanza=STANZA):
    """One whole run (or test run) of a collector. Asserts that every line it logged reached
    restcollector.log, and returns what it said."""
    raw = Reads(dict({"collect_url": API, "interval": "60", "retry_type": "disabled"},
                     **(params or {})))
    settings = Reads(account or {})
    read_account = None
    if account is not None:
        raw["account"] = "orders"
        read_account = lambda name: settings if name == "orders" else None  # noqa: E731
    secrets = Reads(secrets or {})
    api, store, fake = api or Api(), store or KVStore(), FakeTime()
    if test:
        result = testrun.run_test(
            stanza, raw, None, None, read_account, secrets.get, lambda: sorted(secrets), None,
            lambda: store, None, opener=api, clock=fake.clock, wall=fake.wall, now=NOW,
            sleep=fake.wait)
        return Outcome(result["ok"], result["message"], json.dumps(result), raw.seen, settings.seen,
                       secrets.seen)

    tap, lost = Tap(), []
    handler = rc.log.handlers[0]
    handler.handleError = lambda record: lost.append(record.msg)
    before = env["log"].stat().st_size
    rc.log.addHandler(tap)
    try:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        ok = rc.collect(
            stanza, raw, env["checkpoints"], EventWriter(stream, sys.stderr), opener=api, now=NOW,
            flush=stream.flush, read_secret=secrets.get, read_account=read_account,
            clock=fake.clock, wall=fake.wall, stop=fake, open_store=lambda: store,
            write_secret=lambda name, value: None)
    finally:
        rc.log.removeHandler(tap)
    handler.flush()
    written = env["log"].read_bytes()[before:].decode("utf-8")
    assert not lost, "log lines were dropped"
    assert written.count("\n") == len(tap.lines), "a logged line is not in the file"
    with open(env["checkpoints"] + "/" + core.status_name(stanza), encoding="utf-8") as record:
        message = core.decode_last_run(record.read())["message"]
    return Outcome(ok, message, written + message, raw.seen, settings.seen, secrets.seen)


def said_wrong(outcome):
    return "UnicodeEncodeError" in outcome.said or "unexpected error" in outcome.said


def shapes(name, kind, good):
    """The ways one setting's text can carry half a pair."""
    values = [BAD, "a" + BAD, "${'" + BAD + "'}"]
    if kind == "url":
        values += [good + "/" + BAD, good + "?q=" + BAD, "https://" + BAD + ".example.test/"]
    if kind == "pairs":
        for pair in ({"name": "a" + BAD, "value": "v"}, {"name": "a", "value": "v" + BAD},
                     {"name": "a", "value": "${'%s'}" % BAD}):
            # The JSON escape is plain ASCII until it is parsed; the raw character is not.
            values += [json.dumps([pair]), json.dumps([pair], ensure_ascii=False)]
    if kind == "json":
        for value in (["a" + BAD], [{"id": "a" + BAD}], [{"k" + BAD: 1}], {"id": BAD}):
            values += [json.dumps(value), json.dumps(value, ensure_ascii=False)]
    if name in ("collect_body", "discover_body"):
        values.append(json.dumps({"a": BAD}))
    if "expression" in name:
        values += ["k=" + BAD, BAD + "=epoch"]
    return values


def base_for(name):
    """The settings ``name`` needs to count (its ``when`` conditions, and theirs, each with its
    first choice), and a sample for each other setting those choices cannot do without."""
    out = {}

    def need(other):
        for key, words in (schema.setting(other).get("when") or {}).items():
            if key not in out:
                out[key] = words[0]
                need(key)

    need(name)
    for other, sample in SAMPLES.items():
        when = schema.setting(other).get("when")
        if other != name and when and all(out.get(k) in words for k, words in when.items()):
            out.setdefault(other, sample)
    return out


@pytest.mark.parametrize("name", schema.names())
def test_no_collector_setting_ends_a_run_in_an_unexpected_error(env, name):
    base = base_for(name)
    if name in SAMPLES:
        base[name] = SAMPLES[name]
    good = run(env, base)
    assert good.ok, "the sweep cannot reach %s: %s" % (name, good.message)
    read, wrong = set(), []
    for value in shapes(name, schema.setting(name)["kind"], API):
        for test in (False, True):
            outcome = run(env, dict(base_for(name), **{name: value}), test=test)
            read |= outcome.reads
            if said_wrong(outcome):
                wrong.append((ascii(value), test, outcome.message))
    assert not wrong
    assert name in read or name in APPLIED_BY_SPLUNK, "no run here reads %s" % name


@pytest.mark.parametrize("name", schema.names())
def test_no_collector_setting_breaks_a_save(name):
    for value in shapes(name, schema.setting(name)["kind"], API):
        settings = dict({"collect_url": API}, **base_for(name))
        settings[name] = value
        for escaped in (True, False):
            body = json.dumps({"action": "create", "name": "n", "settings": settings},
                              ensure_ascii=escaped)
            lines = []
            status, payload = collectorscore.handle_request(
                "POST", body, Gateway(), Statuses(), user="alice", log=lines.append)
            assert status in (200, 201, 400), (ascii(value), status, payload)
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            "\n".join(lines).encode("utf-8")


def save(settings):
    gateway = Gateway()
    body = json.dumps({"action": "create", "name": "n",
                       "settings": dict({"collect_url": API}, **settings)})
    status, payload = collectorscore.handle_request("POST", body, gateway, Statuses(),
                                                    user="alice", log=lambda line: None)
    return status, json.dumps(payload), gateway.calls


@pytest.mark.parametrize("name", ["collect_params", "discover_params",
                                  "collect_headers", "discover_headers"])
@pytest.mark.parametrize("part", ["name", "value"])
def test_a_parameter_or_header_holding_half_a_pair_is_refused_on_save_by_its_entry(env, name, part):
    pair = dict({"name": "X-Q", "value": "v"}, **{part: MARKER + BAD})
    settings = dict(base_for(name), **{name: json.dumps([pair])})
    status, text, calls = save(settings)
    assert status == 400 and name in text and "entry 1" in text and "surrogate" in text
    assert MARKER not in text
    assert not [c for c in calls if c.startswith("create")]
    for test in (False, True):
        outcome = run(env, settings, test=test)
        assert not outcome.ok and name in outcome.message and "surrogate" in outcome.message
        assert MARKER not in outcome.said


FIELD_SETTINGS = [prefix + field for prefix in ("", "discover_")
                  for field in ("offset_field", "limit_field", "page_field", "size_field")]


@pytest.mark.parametrize("name", FIELD_SETTINGS)
def test_a_paging_parameter_name_holding_half_a_pair_is_refused_by_name(env, name):
    settings = dict(base_for(name), **{name: MARKER + BAD})
    status, text, calls = save(settings)
    assert status == 400 and name in text and "surrogate" in text and MARKER not in text
    assert not [c for c in calls if c.startswith("create")]
    for test in (False, True):  # a stanza edited by hand skips the save
        outcome = run(env, settings, test=test)
        assert not outcome.ok and name in outcome.message and "surrogate" in outcome.message
        assert MARKER not in outcome.said


# ------------------------------------------------------------- accounts

# What an account of each type needs to work. A new type fails here by name.
ACCOUNTS = {
    "none": {}, "basic": {"username": "al"}, "token": {},
    "login": {"username": "al", "login_url": LOGIN, "token_attribute": "access_token"},
    "oauth": {"login_url": LOGIN, "client_id": "cid"},
    "google_service_account": {"scopes": "https://www.googleapis.com/auth/x"},
    "hmac": {"hmac_nonce_header": "X-Nonce"}}
# The other ways a type is set up, each reading settings the first does not. With each: what a run
# needs besides.
VARIANTS = {
    "oauth": [({"client_authentication": "basic"}, {}, {})],
    "hmac": [({"hmac_key_encoding": "base64"}, {"hmac_key": "aGstMTIzNDU2Nzg5"}, {}),
             ({"hmac_key_encoding": "hex"}, {"hmac_key": "0a1b2c3d4e5f"}, {})],
    "token": [({"token_location": "body"}, {},
               {"collect_method": "post_with_body", "collect_body": "${token}"})]}
SECRETS = {"password": "pass-1234", "api_token": "tok-1234", "client_secret": "cs-12345",
           "refresh_token": "rt-12345", "hmac_key": "hk-12345"}
TEMPLATES = [
    {"collect_params": '[{"name":"k","value":"${secret:extra}"}]'},
    {"collect_headers": '[{"name":"k","value":"${secret:extra|base64}"}]'},
    {"collect_method": "post_with_body", "collect_body": "${secret:extra|json}"},
    {"collect_url": API + "/${secret:extra|urlencode}"}]

_KEY_FILE = []


def key_file(**changes):
    """A service account key; the RSA key is made once (it is what costs time here)."""
    if not _KEY_FILE:
        _KEY_FILE.append(keys.key_file(2048))
    return json.dumps(dict(_KEY_FILE[0], **changes))


def secrets_for(kind):
    return {name: key_file() if name == "service_account_key" else SECRETS[name]
            for name in auth.TYPE_SECRETS[kind]}


@pytest.mark.parametrize("kind", sorted(auth.ACCOUNT_SETTINGS))
def test_no_account_setting_or_secret_ends_a_run_in_an_unexpected_error(env, kind):
    # Masking the forms of a long private key costs most of a second a run: a Google account gets
    # one shape per setting, and its named secrets are left to the other types.
    google = kind == "google_service_account"
    variants = [({}, {}, {})] + VARIANTS.get(kind, [])
    read, wrong = set(), []
    for variant, secret_variant, collector in variants:
        account = dict({"authentication": kind}, **ACCOUNTS[kind], **variant)
        secrets = dict(secrets_for(kind), **secret_variant)
        for test in (False, True):
            good = run(env, collector, account=account, secrets=secrets, test=test)
            assert good.ok, "the sweep cannot sign in as %s %s: %s" % (kind, variant, good.message)
        for name in auth.ACCOUNT_SETTINGS[kind]:
            values = shapes(name, auth.ACCOUNT_FIELDS[name]["kind"], LOGIN)
            values += ["${token}" + BAD, "${signature}" + BAD]
            for value in values[1:2] if google else values:
                for test in (False, True):
                    outcome = run(env, collector, account=dict(account, **{name: value}),
                                  secrets=secrets, test=test)
                    read |= outcome.account_reads
                    if said_wrong(outcome):
                        wrong.append((name, ascii(value), test, outcome.message))
    missed = set(auth.ACCOUNT_SETTINGS[kind]) - read
    assert not wrong
    assert not missed, "no run here reads %s" % missed

    account = dict({"authentication": kind}, **ACCOUNTS[kind])
    secrets = secrets_for(kind)
    for name in auth.TYPE_SECRETS[kind]:
        if name == "service_account_key":
            values = [BAD, key_file(client_email="a" + BAD + "@b.c"),
                      key_file(private_key_id=BAD), key_file(project_id=BAD)]
        else:
            values = [BAD, "se" + BAD + "cret-1", SECRETS[name] + BAD]
        for value in values:
            for test in (False, True):
                outcome = run(env, account=account, secrets=dict(secrets, **{name: value}),
                              test=test)
                assert not said_wrong(outcome), (name, test, outcome.message)
                assert name in outcome.secret_reads, "no run here reads the secret %s" % name
    for params in [] if google else TEMPLATES:  # a named secret, in each place one can go
        for test in (False, True):
            outcome = run(env, params, account=account,
                          secrets=dict(secrets, extra="x" + BAD), test=test)
            assert not said_wrong(outcome), (params, test, outcome.message)


# ------------------------------------------------------------- answers

_DISCOVER = {"discover_type": "http_request", "discover_url": "https://api.example.test/things",
             "discover_data_field": "items", "discover_item_field": "id"}
_PAGED = {"pagination_type": "response_body", "response_attribute": "next", "data_field": "items"}
_STATE = {"state_tracking": "true", "data_field": "items", "state_update_expression": "k=epoch",
          "state_merge_expression": "k=latest"}
ANSWER_SETTINGS = {
    "plain": {},
    "cursor": dict(_PAGED, next_parameter="cursor"),
    "next_url": _PAGED,
    "item_in_url": dict(_DISCOVER, collect_url=API + "/${item.id|urlencode}"),
    "item_in_params": dict(_DISCOVER, collect_params='[{"name":"i","value":"${item.id}"}]'),
    "item_in_headers": dict(_DISCOVER, collect_headers='[{"name":"i","value":"${item.id}"}]'),
    "item_in_body": dict(_DISCOVER, collect_method="post_with_body", collect_body="${item|json}"),
    "item_in_base64": dict(_DISCOVER, collect_method="post_with_body",
                           collect_body="${item.id|base64}"),
    "state": _STATE,
    "state_greatest": dict(_STATE, state_merge_expression="k=greatest"),
    "state_per_item": dict(_DISCOVER, **_STATE),
    "response_header": {"event_fields": '[{"name":"f","value":"${response.headers.x-a}"}]',
                        "capture_response_headers": "true", "safe_headers": "X-A"}}
PAGES = [
    {"items": [{"id": 1, "epoch": 5}], "next": BAD},
    {"items": [{"id": BAD, "epoch": BAD, "k" + BAD: BAD}], "next": None},
    {"items": BAD}, BAD, [BAD], {BAD: {BAD: BAD}},
    {"items": [{"id": "a", "epoch": 1}], "next": "https://api.example.test/records?c=" + BAD}]
HOSTILE_HEADERS = {"X-A": BAD, "Retry-After": BAD,
                   "Link": '<https://api.example.test/%s>; rel="next"' % BAD}


@pytest.mark.parametrize("which", sorted(ANSWER_SETTINGS))
def test_no_answer_of_the_api_ends_a_run_in_an_unexpected_error(env, which):
    wrong = []
    for page in PAGES:
        for status in (200, 500):
            for test in (False, True):
                outcome = run(env, ANSWER_SETTINGS[which], Api(page, status=status,
                              headers=HOSTILE_HEADERS), test=test)
                if said_wrong(outcome):
                    wrong.append((ascii(page), status, test, outcome.message))
    assert not wrong


@pytest.mark.parametrize("charset", ["utf-8", "utf-7", "utf-16", "unicode_escape",
                                     "raw_unicode_escape", "idna", "punycode", "undefined"])
def test_no_character_set_of_an_answer_ends_a_run_in_an_unexpected_error(env, charset):
    wrong = []
    content_type = "application/json; charset=" + charset
    for page in (PAGES[1], PAGES[0]):
        text = json.dumps(page, ensure_ascii=False)
        bodies = [json.dumps(page).encode()]  # the escape, plain ASCII
        bodies.append(text.encode(charset if charset in ("utf-7", "utf-16") else "utf-8",
                                  "surrogatepass"))
        for body in bodies:
            for which in ("plain", "cursor"):
                for test in (False, True):
                    outcome = run(env, ANSWER_SETTINGS[which], Api(body, content_type=content_type),
                                  test=test)
                    if said_wrong(outcome):
                        wrong.append((body[:60], which, test, outcome.message))
    assert not wrong


@pytest.mark.parametrize("response_format, body", [
    ("xml", b"<a><b>&#55296;</b></a>"), ("text", b"+2AA-"),
    ("ndjson", b'{"id":"\\ud800"}\n{"id":1}')])
def test_no_discover_answer_ends_a_run_in_an_unexpected_error(env, response_format, body):
    params = dict(_DISCOVER, discover_data_field="b" if response_format == "xml" else "",
                  discover_item_field="", discover_response_format=response_format,
                  collect_params='[{"name":"i","value":"${item}"}]')
    for content_type in ("text/xml", "text/plain; charset=utf-7",
                         "text/plain; charset=unicode_escape"):
        for test in (False, True):
            outcome = run(env, params, Api(body, content_type=content_type), test=test)
            assert not said_wrong(outcome), (content_type, test, outcome.message)


TOKENS = [
    {"access_token": BAD}, {"access_token": "tok" + BAD, "refresh_token": "ref-12345"},
    {"access_token": "tok-12345", "refresh_token": "ref" + BAD},
    {"access_token": "tok-12345", "token_type": BAD},
    {"access_token": "tok-12345", "expires_in": BAD}, BAD, {BAD: BAD}, {"error": BAD}]


@pytest.mark.parametrize("kind", ["login", "oauth", "google_service_account"])
def test_no_answer_to_a_sign_in_ends_a_run_in_an_unexpected_error(env, kind):
    wrong = []
    variants = [{}]
    if kind == "oauth":
        variants.append({"rotate_refresh_token": "true"})
    if kind == "login":
        variants.append({"token_attribute": "", "token_from_header": "X-Token"})
    for variant in variants:
        account = dict({"authentication": kind}, **ACCOUNTS[kind])
        account.update(variant)
        for token in TOKENS:
            for test in (False, True):
                api = Api(token=token, token_headers={"X-Token": "t" + BAD})
                outcome = run(env, {"collect_params": '[{"name":"t","value":"${token}"}]'}, api,
                              account=account, secrets=secrets_for(kind), test=test)
                if said_wrong(outcome):
                    wrong.append((ascii(token), variant, test, outcome.message))
    assert not wrong


@pytest.mark.parametrize("kind", ["login", "oauth", "google_service_account"])
def test_no_character_set_of_a_sign_in_answer_ends_a_run_in_an_unexpected_error(env, kind):
    account = dict({"authentication": kind}, **ACCOUNTS[kind])
    for charset in ("undefined", "punycode", "idna", "utf-16"):
        for test in (False, True):
            api = Api(token_type="application/json; charset=" + charset)
            outcome = run(env, {}, api, account=account, secrets=secrets_for(kind), test=test)
            assert not said_wrong(outcome), (charset, test, outcome.message)


# ------------------------------------------------------------- state and names

@pytest.mark.parametrize("document", [
    {"_key": "k", "state": json.dumps({"k": "a" + BAD, "j": 1})}, {"state": BAD},
    {"state": json.dumps({"k" + BAD: 1})}, {BAD: BAD}])
def test_no_saved_state_ends_a_run_in_an_unexpected_error(env, document):
    params = {"state_tracking": "true", "collect_params": '[{"name":"s","value":"${state.k}"}]'}
    for test in (False, True):
        outcome = run(env, params, store=KVStore(document), test=test)
        assert not said_wrong(outcome), (test, outcome.message)


@pytest.mark.parametrize("params", [{}, {"state_tracking": "true"}], ids=["plain", "state"])
def test_no_collector_name_or_account_type_ends_a_run_in_an_unexpected_error(env, params):
    for test in (False, True):
        outcome = run(env, params, stanza="restcollector://a" + BAD, test=test)
        assert not said_wrong(outcome), (test, outcome.message)
        outcome = run(env, params, account={"authentication": BAD}, test=test)
        assert not said_wrong(outcome), (test, outcome.message)
