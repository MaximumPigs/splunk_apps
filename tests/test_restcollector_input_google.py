"""Whole runs of a collector whose account is a Google service account (a fake transport and
a fake token endpoint): the token exchange, the headers, the failures, and that no key, JWT or
token reaches a log record, an event or the last-run record."""
import base64
import json
import logging
import urllib.parse

import pytest

import restcollector as rc
import restcollector_core as core
import restcollector_sa_testkeys as keys
from test_restcollector_input import (  # noqa: F401  (env and validating are fixtures)
    NOW, AccountDefinition, FakeWriter, Reply, Transport, env, log_text, run, sent, state_file,
    validating)
import os

SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
API = "https://admin.googleapis.com/admin/directory/v1/users"
KEY = "service_account_key"
GOOGLE = {"collect_url": API, "authentication": "google_service_account", "scopes": SCOPE}
TOKEN = "ya29.a0-token-Zq81xYv"


def key_text(**changes):
    return json.dumps(keys.key_file(2048, **changes), separators=(",", ":"))


def token_reply(token=TOKEN, **more):
    return Reply(json.dumps(dict({"access_token": token, "token_type": "Bearer", "expires_in": 3599},
                                 **more)).encode())


def secrets(text=None):
    return {KEY: text if text is not None else key_text()}


def assertion_of(transport, index=0):
    return urllib.parse.parse_qs(sent(transport, index)[3])["assertion"][0]



def test_a_run_exchanges_one_jwt_and_every_request_carries_the_token(env):
    transport = Transport(token_reply(), Reply(b'[{"id":1},{"id":2}]'))
    ok, writer = run(env, transport, GOOGLE, secrets=secrets())
    assert ok and len(writer.events) == 2 and len(transport.requests) == 2
    method, url, headers, body = sent(transport, 0)
    assert (method, url) == ("POST", keys.TOKEN_URI)
    form = urllib.parse.parse_qs(body)
    assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
    head, claims, _ = form["assertion"][0].split(".")
    decode = lambda part: json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))  # noqa: E731
    assert decode(head)["alg"] == "RS256"
    assert decode(claims)["iss"] == keys.EMAIL and decode(claims)["scope"] == SCOPE
    assert decode(claims)["iat"] == NOW and decode(claims)["exp"] == NOW + 3600
    assert "sub" not in decode(claims)
    assert sent(transport, 1)[2]["authorization"] == "Bearer " + TOKEN


def test_the_subject_is_the_sub_claim_and_token_is_usable_in_a_template(env):
    transport = Transport(token_reply(), Reply(b"[]"))
    params = dict(GOOGLE, subject="boss@example.com",
                  collect_params='[{"name":"access","value":"${token}"}]')
    ok, _ = run(env, transport, params, secrets=secrets())
    assert ok and sent(transport, 1)[1].endswith("access=" + TOKEN)
    claims = assertion_of(transport).split(".")[1]
    assert json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["sub"] == "boss@example.com"


def test_a_401_gets_one_new_token_and_one_retry(env):
    transport = Transport(token_reply("old-token-1111"), Reply(status=401), token_reply("new-token-2222"),
                          Reply(b'[{"a":1}]'))
    ok, writer = run(env, transport, GOOGLE, secrets=secrets())
    assert ok and len(writer.events) == 1
    assert sent(transport, 1)[2]["authorization"] == "Bearer old-token-1111"
    assert sent(transport, 3)[2]["authorization"] == "Bearer new-token-2222"


def test_a_second_401_fails_the_run_and_does_not_move_the_range(env):
    transport = Transport(token_reply("old-token-1111"), Reply(status=401), token_reply("new-token-2222"),
                          Reply(status=401))
    ok, writer = run(env, transport, GOOGLE, secrets=secrets())
    assert not ok and writer.events == []
    assert "HTTP 401 again after signing in again" in log_text(env)
    assert not os.path.exists(state_file(env))


def error_reply(status, body):
    return Reply(body, status=status)


def test_a_refused_token_request_names_the_oauth_error_code_and_ends_the_run(env):
    body = json.dumps({"error": "invalid_grant", "error_description": "Invalid JWT: SECRET-DETAIL"}).encode()
    transport = Transport(error_reply(400, body))
    ok, writer = run(env, transport, dict(GOOGLE, retry_type="disabled"), secrets=secrets())
    assert not ok and writer.events == [] and len(transport.requests) == 1
    text = log_text(env)
    assert "the token request was refused (HTTP 400, invalid_grant); check that the key is current" in text
    assert "SECRET-DETAIL" not in text


def test_a_key_edited_in_the_store_to_an_invalid_one_fails_the_run_without_a_request(env):
    transport = Transport()
    ok, writer = run(env, transport, GOOGLE, secrets=secrets(key_text(token_uri="https://evil.example/t")))
    assert not ok and transport.requests == []
    assert ("the account orders holds a service account key that is not valid: token_uri must be "
            "https://oauth2.googleapis.com/") in log_text(env)


def test_a_missing_key_names_the_account(env):
    ok, _ = run(env, Transport(), GOOGLE, secrets={})
    assert not ok and "the account orders has no secret service_account_key" in log_text(env)


KEY_PARAMS = '[{"name":"k","value":"${secret:service_account_key}"}]'


def test_a_template_cannot_read_the_key(env):
    """A collector saved before the save-time check, or written into the conf by hand."""
    params = dict(GOOGLE, collect_params=KEY_PARAMS)
    transport = Transport()
    ok, writer = run(env, transport, params, secrets=secrets())
    assert not ok and writer.events == []
    assert ("collect_params: the secret service_account_key of a Google service account signs the "
            "token request only; it cannot be used in a template") in log_text(env)
    # Refused with the settings, so not even the token is asked for.
    assert transport.requests == []


@pytest.mark.parametrize("setting,more", [
    ("collect_params", {"collect_params": KEY_PARAMS}),
    ("discover_params", {"collect_url": API + "/${id}", "discover_type": "http_request",
                         "discover_url": API, "discover_params": KEY_PARAMS}),
], ids=["collect", "discover"])
def test_saving_a_collector_that_reads_the_key_is_refused(validating, setting, more):
    accounts, _ = validating
    accounts["orders"] = {"authentication": "google_service_account", "scopes": SCOPE}
    params = dict({"collect_url": API, "account": "orders"}, **more)
    with pytest.raises(ValueError) as info:
        rc.RestCollector().validate_input(AccountDefinition(**params))
    assert str(info.value) == (setting + ": the secret service_account_key of a Google service "
                               "account signs the token request only; it cannot be used in a template")


class Capture(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())
        if record.exc_info:
            self.messages.append(repr(record.exc_info[1]))


def material(transport):
    pem = keys.pem(2048)
    pieces = [pem.strip(), "".join(pem.splitlines()[1:-1]), key_text(), json.dumps(pem)[1:-1]]
    pieces += [line for line in pem.splitlines()[1:-1]]
    if transport.requests:
        pieces += [assertion_of(transport), assertion_of(transport).split(".")[2]]
    return pieces + [TOKEN, "old-token-1111", "new-token-2222", "Bearer " + TOKEN]


SCENARIOS = [
    ("ok", GOOGLE, lambda: [token_reply(), Reply(b'[{"id":1}]')], None),
    ("401 twice", GOOGLE, lambda: [token_reply("old-token-1111"), Reply(status=401), token_reply("new-token-2222"),
                                   Reply(status=401)], None),
    ("invalid_grant", dict(GOOGLE, retry_type="disabled"),
     lambda: [error_reply(400, b'{"error":"invalid_grant","error_description":"x"}')], None),
    ("bad answer", GOOGLE, lambda: [Reply(b"junk")], None),
    ("no token", GOOGLE, lambda: [Reply(b'{"token_type":"Bearer"}')], None),
    ("server error", dict(GOOGLE, collect_params='[{"name":"t","value":"${token}"}]'),
     lambda: [token_reply(), Reply(status=500)], None),
    ("stored key invalid", GOOGLE, lambda: [], key_text(type="x")),
]


@pytest.mark.parametrize("name,params,answers,text", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_no_log_record_event_or_status_holds_key_jwt_or_token_material(env, name, params, answers, text):
    """Capturing handler with no filter: fails if any code path formats a value into a record
    (the redacting filter is only the second layer). Checked by mutation: logging the JWT
    in AuthSession turns it red."""
    capture = Capture()
    # First in line: the file handler's redacting filter rewrites the record in place, so a
    # handler after it would only ever see the masked text.
    rc.log.handlers.insert(0, capture)
    level = rc.log.level
    rc.log.setLevel(logging.DEBUG)  # the most a run can say
    transport = Transport(*answers())
    try:
        ok, writer = run(env, transport, params, secrets=secrets(text))
    finally:
        rc.log.setLevel(level)
        rc.log.removeHandler(capture)
    assert capture.messages, name
    blob = "\n".join(capture.messages + [e.data for e in writer.events] + [log_text(env)])
    status = os.path.join(env["checkpoints"], core.status_name("restcollector://my_collector"))
    if os.path.exists(status):
        blob += open(status, encoding="utf-8").read()
    for value in material(transport) if transport.requests else material(Transport()):
        assert value not in blob, (name, value[:12])
    if name == "ok":
        assert ok


def test_the_values_do_not_carry_over_to_the_next_run(env):
    run(env, Transport(token_reply(), Reply()), GOOGLE, secrets=secrets())
    assert not rc.redactor.active


def test_an_event_that_echoes_the_token_is_masked(env):
    body = json.dumps({"authorization": "Bearer " + TOKEN, "note": TOKEN})
    ok, writer = run(env, Transport(token_reply(), Reply(body.encode())), GOOGLE, secrets=secrets())
    assert ok and TOKEN not in writer.events[0].data
