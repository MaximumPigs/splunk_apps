"""Whole runs of a collector whose account is OAuth (a fake transport and a fake token
server and secret store): the token and refresh requests, the 401 path, rotation and its
write-back, and that no secret or token reaches a log record, an event or the last-run
record."""
import base64
import json
import logging
import os
import urllib.parse

import pytest

import restcollector as rc
import restcollector_auth_core as auth_core
import restcollector_core as core
from test_restcollector_auth_core import b64_spellings
from test_restcollector_input import (  # noqa: F401  (env is a fixture)
    FakeWriter, Reply, Transport, env, log_text, run, sent, state_file)

API = "https://api.example.test/records"
TOKEN_URL = "https://idp.example.test/oauth/token"
REFRESH_URL = "https://idp.example.test/oauth/refresh"
OAUTH = {"collect_url": API, "authentication": "oauth", "login_url": TOKEN_URL,
         "auth_request_params": '[{"name":"grant_type","value":"client_credentials"},'
                                '{"name":"client_id","value":"cid-1"}]',
         "refresh_grant_params": '[{"name":"grant_type","value":"refresh_token"},'
                                 '{"name":"client_id","value":"cid-1"}]',
         "retry_type": "disabled"}
CLIENT_SECRET = "client-secret-Q7x9"
STORED_RT = "stored-refresh-AAAA1111"
NEW_RT = "rotated-refresh-BBBB2222"


def token_reply(access="access-0001", refresh=None, **more):
    body = {"access_token": access, "token_type": "Bearer", "expires_in": 300}
    if refresh is not None:
        body["refresh_token"] = refresh
    body.update(more)
    return Reply(json.dumps(body).encode())


def refusal(status, code="invalid_grant", description="SECRET-DETAIL"):
    return Reply(json.dumps({"error": code, "error_description": description}).encode(),
                 status=status)


class Store:
    """A dict-backed secret store whose writes are recorded."""

    def __init__(self, **held):
        self.values = dict({"client_secret": CLIENT_SECRET}, **held)
        self.writes = []
        self.fail = None

    def write(self, name, value):
        if self.fail is not None:
            raise self.fail
        self.writes.append((name, value))
        self.values[name] = value


def go(env, answers, params=None, store=None, **kwargs):
    store = store or Store()
    transport = Transport(*answers)
    ok, writer = run(env, transport, dict(OAUTH, **(params or {})), secrets=store.values,
                     write_secret=store.write, **kwargs)
    return ok, writer, transport, store


def form_of(transport, index):
    return urllib.parse.parse_qsl(sent(transport, index)[3], keep_blank_values=True)


def test_without_a_stored_refresh_token_one_token_request_then_the_token_is_sent(env):
    ok, writer, transport, store = go(env, [token_reply(refresh=NEW_RT), Reply(b'[{"id":1},{"id":2}]')])
    assert ok and len(writer.events) == 2 and len(transport.requests) == 2
    method, url, headers, _ = sent(transport, 0)
    assert (method, url) == ("POST", TOKEN_URL)
    assert headers["content-type"] == "application/x-www-form-urlencoded"
    assert form_of(transport, 0) == [("grant_type", "client_credentials"), ("client_id", "cid-1"),
                                     ("client_secret", CLIENT_SECRET)]
    assert sent(transport, 1)[1] == API
    assert sent(transport, 1)[2]["authorization"] == "Bearer access-0001"
    # rotation is off: a refresh token the server returns is never written
    assert store.writes == []


def test_a_stored_refresh_token_is_used_first_at_the_refresh_url(env):
    params = {"refresh_url": REFRESH_URL}
    ok, writer, transport, store = go(env, [token_reply("fresh-9999"), Reply(b'[{"id":1}]')], params,
                                      Store(refresh_token=STORED_RT))
    assert ok and len(transport.requests) == 2
    assert sent(transport, 0)[1] == REFRESH_URL
    assert form_of(transport, 0) == [("grant_type", "refresh_token"), ("client_id", "cid-1"),
                                     ("refresh_token", STORED_RT), ("client_secret", CLIENT_SECRET)]
    assert sent(transport, 1)[2]["authorization"] == "Bearer fresh-9999"
    assert store.writes == []


def test_the_refresh_goes_to_the_token_url_when_there_is_no_refresh_url(env):
    ok, _, transport, _ = go(env, [token_reply(), Reply()], store=Store(refresh_token=STORED_RT))
    assert ok and sent(transport, 0)[1] == TOKEN_URL
    assert ("refresh_token", STORED_RT) in form_of(transport, 0)


def test_rotation_writes_the_new_refresh_token_once(env):
    ok, _, transport, store = go(env, [token_reply(refresh=NEW_RT), Reply()],
                                 {"rotate_refresh_token": "true"}, Store(refresh_token=STORED_RT))
    assert ok and store.writes == [("refresh_token", NEW_RT)]
    assert "saved the new refresh token of the account orders" in log_text(env)
    assert NEW_RT not in log_text(env)


def test_rotation_writes_the_first_token_a_token_request_returns(env):
    ok, _, _, store = go(env, [token_reply(refresh=NEW_RT), Reply()], {"rotate_refresh_token": "true"})
    assert ok and store.writes == [("refresh_token", NEW_RT)]


def test_the_same_refresh_token_back_is_not_written_again(env):
    ok, _, _, store = go(env, [token_reply(refresh=STORED_RT), Reply()],
                         {"rotate_refresh_token": "true"}, Store(refresh_token=STORED_RT))
    assert ok and store.writes == []


def test_an_answer_without_a_refresh_token_keeps_the_stored_one(env):
    ok, _, _, store = go(env, [token_reply(), Reply()], {"rotate_refresh_token": "true"},
                         Store(refresh_token=STORED_RT))
    assert ok and store.writes == [] and store.values["refresh_token"] == STORED_RT


@pytest.mark.parametrize("status", [400, 401, 403])
def test_a_refused_stored_refresh_token_falls_back_to_the_token_request_once(env, status):
    ok, writer, transport, store = go(
        env, [refusal(status, "invalid_token"), token_reply("access-2"), Reply(b'[{"id":1}]')],
        store=Store(refresh_token=STORED_RT))
    assert ok and len(writer.events) == 1 and len(transport.requests) == 3
    assert ("refresh_token", STORED_RT) in form_of(transport, 0)
    assert ("grant_type", "client_credentials") in form_of(transport, 1)
    assert sent(transport, 2)[2]["authorization"] == "Bearer access-2"
    text = log_text(env)
    assert ("WARNING collector my_collector: the stored refresh token of the account orders was "
            "refused (HTTP %d, invalid_token); getting a token with auth_request_params "
            "instead" % status) in text
    assert "SECRET-DETAIL" not in text and STORED_RT not in text


ADVICE = ("; if this warning comes back, edit the account and press Delete under Refresh token "
          "and save, or enter a new one")
WARNING_STEM = ("WARNING collector my_collector: the stored refresh token of the account orders was "
                "refused (HTTP %d, %s); getting a token with auth_request_params instead")


@pytest.mark.parametrize("rotate", ["false", "true"])
@pytest.mark.parametrize("status", [400, 401, 403])
def test_a_stored_refresh_token_refused_as_invalid_grant_says_how_to_clear_or_replace_it(
        env, status, rotate):
    ok, _, _, _ = go(env, [refusal(status, "invalid_grant"), token_reply("access-2"), Reply(b"[]")],
                     {"rotate_refresh_token": rotate}, Store(refresh_token=STORED_RT))
    assert ok
    text = log_text(env)
    assert (WARNING_STEM % (status, "invalid_grant")) + ADVICE in text
    # The advice ends the line: nothing follows it that a reader could take for part of it.
    line = [l for l in text.splitlines() if "was refused" in l][0]
    assert line.endswith(ADVICE) and "SECRET-DETAIL" not in text and STORED_RT not in text


@pytest.mark.parametrize("code", ["invalid_token", "invalid_client", "unauthorized_client",
                                  "invalid_scope", "invalid_request", "unsupported_grant_type",
                                  "access_denied", "not_in_the_list", None])
def test_a_stored_refresh_token_refused_for_another_reason_keeps_the_warning_without_advice(env, code):
    # invalid_client and unauthorized_client point at the client id or secret, not at the token.
    answer = refusal(401, code) if code else Reply(status=401)
    ok, _, _, _ = go(env, [answer, token_reply("access-2"), Reply(b"[]")],
                     store=Store(refresh_token=STORED_RT))
    assert ok
    line = [l for l in log_text(env).splitlines() if "was refused" in l][0]
    shown = code if code in auth_core.OAUTH_REFUSALS else None
    expected = WARNING_STEM % (401, shown) if shown else (
        "WARNING collector my_collector: the stored refresh token of the account orders was refused "
        "(HTTP 401); getting a token with auth_request_params instead")
    assert line.endswith(expected) and "Delete" not in line


def test_a_refresh_token_got_earlier_in_the_run_refused_as_invalid_grant_has_no_advice(env):
    # Not the stored one: the account page has nothing to delete (the 401 path, mid-run).
    answers = [token_reply("access-1", refresh=STORED_RT), Reply(status=401),
               refusal(400, "invalid_grant"), token_reply("access-3"), Reply(b'[{"a":1}]')]
    ok, _, _, _ = go(env, answers)
    assert ok
    text = log_text(env)
    assert "refresh token of the account orders was refused (HTTP 400, invalid_grant)" in text
    assert "Delete" not in text and "the stored refresh token" not in text


def test_the_stored_refresh_token_refused_after_a_401_part_way_through_has_no_advice(env):
    # The owner's choice: the refresh after a 401 is not told apart, even when the token it sends is
    # still the stored one (the first answer gave no new one); the next run starts from the stored
    # token and gives the advice then. The README says so.
    answers = [token_reply("access-1"), Reply(status=401), refusal(400, "invalid_grant"),
               token_reply("access-3"), Reply(b'[{"a":1}]')]
    ok, _, transport, _ = go(env, answers, store=Store(refresh_token=STORED_RT))
    assert ok
    assert ("refresh_token", STORED_RT) in form_of(transport, 0)
    assert ("refresh_token", STORED_RT) in form_of(transport, 2)
    text = log_text(env)
    assert ("WARNING collector my_collector: the refresh token of the account orders was refused (HTTP 400, "
            "invalid_grant); getting a token with auth_request_params instead") in text
    assert "Delete" not in text and "the stored refresh token" not in text


def test_a_token_request_refused_after_the_fallback_ends_the_run_with_fixed_text(env):
    ok, writer, transport, _ = go(
        env, [refusal(401, "invalid_token"), refusal(401, "invalid_client")],
        store=Store(refresh_token=STORED_RT))
    assert not ok and writer.events == [] and len(transport.requests) == 2
    text = log_text(env)
    assert "the token request was refused (HTTP 401, invalid_client); check the client secret of " \
           "the account orders" in text
    assert "SECRET-DETAIL" not in text and CLIENT_SECRET not in text
    assert not os.path.exists(state_file(env))


@pytest.mark.parametrize("answer", [Reply(status=500), Reply(b"junk"), Reply(b'{"x":1}'),
                                    Reply(status=429)])
def test_other_refresh_failures_end_the_run_without_a_fallback(env, answer):
    ok, writer, transport, _ = go(env, [answer], store=Store(refresh_token=STORED_RT))
    assert not ok and writer.events == [] and len(transport.requests) == 1
    assert not os.path.exists(state_file(env))


def test_a_wrong_client_secret_names_the_account_and_indexes_nothing(env):
    ok, writer, transport, _ = go(env, [refusal(401, "invalid_client")])
    assert not ok and writer.events == [] and len(transport.requests) == 1
    assert "invalid_client" in log_text(env) and "account orders" in log_text(env)


def test_a_missing_client_secret_names_the_account_and_sends_nothing(env):
    store = Store()
    del store.values["client_secret"]
    ok, _, transport, _ = go(env, [], store=store)
    assert not ok and transport.requests == []
    assert "the account orders has no secret client_secret" in log_text(env)


PAGED = {"data_field": "items", "pagination_type": "response_body", "response_attribute": "next_url"}


def page(records, next_url=None):
    return Reply(json.dumps({"items": records, "next_url": next_url}).encode())


@pytest.mark.parametrize("failing", [0, 1, 2])
def test_a_401_on_any_page_refreshes_once_and_retries_that_page(env, failing):
    pages = [page([1, 2], "/records?cursor=2"), page([3, 4], "/records?cursor=4"), page([5])]
    answers = [token_reply("access-1", refresh=STORED_RT)]
    for number, reply in enumerate(pages):
        if number == failing:
            answers += [Reply(status=401), token_reply("access-2"), reply]
        else:
            answers.append(reply)
    ok, writer, transport, _ = go(env, answers, PAGED)
    assert ok and [e.data for e in writer.events] == ["1", "2", "3", "4", "5"]
    # token, then the pages; the failing one asked again after one refresh with the token in hand
    refresh = failing + 2
    assert ("grant_type", "refresh_token") in form_of(transport, refresh)
    assert ("refresh_token", STORED_RT) in form_of(transport, refresh)
    assert sent(transport, refresh + 1)[2]["authorization"] == "Bearer access-2"
    assert "a request was answered HTTP 401; got a new token (with the refresh token)" in log_text(env)


def test_a_401_without_a_refresh_token_asks_for_a_new_token_once(env):
    answers = [token_reply("access-1"), Reply(status=401), token_reply("access-2"), Reply(b'[{"a":1}]')]
    ok, writer, transport, _ = go(env, answers)
    assert ok and len(writer.events) == 1
    assert ("grant_type", "client_credentials") in form_of(transport, 2)
    assert sent(transport, 3)[2]["authorization"] == "Bearer access-2"
    assert "got a new token (with auth_request_params)" in log_text(env)


def test_a_refused_refresh_on_the_401_path_falls_back_to_the_token_request(env):
    answers = [token_reply("access-1", refresh=STORED_RT), Reply(status=401), refusal(400, "invalid_grant"),
               token_reply("access-3"), Reply(b'[{"a":1}]')]
    ok, writer, transport, _ = go(env, answers)
    assert ok and len(writer.events) == 1
    assert ("grant_type", "client_credentials") in form_of(transport, 3)
    assert sent(transport, 4)[2]["authorization"] == "Bearer access-3"


def test_a_second_401_fails_the_run_and_does_not_move_the_range(env):
    answers = [token_reply("access-1"), Reply(status=401), token_reply("access-2"), Reply(status=401)]
    ok, writer, _, _ = go(env, answers)
    assert not ok and writer.events == []
    assert "HTTP 401 again after signing in again" in log_text(env)
    assert not os.path.exists(state_file(env))


def test_a_rotated_token_got_on_the_401_path_is_written_and_used_next(env):
    answers = [token_reply("access-1", refresh="rt-one-1111"), Reply(status=401),
               token_reply("access-2", refresh="rt-two-2222"), Reply(b"[]")]
    store = Store()
    go(env, answers, {"rotate_refresh_token": "true"}, store)
    assert store.writes == [("refresh_token", "rt-one-1111"), ("refresh_token", "rt-two-2222")]


@pytest.mark.parametrize("failure", [auth_core.SecretStoreError(403), auth_core.SecretStoreError(0)])
def test_a_failed_write_back_is_one_error_line_and_the_run_carries_on(env, failure):
    store = Store(refresh_token=STORED_RT)
    store.fail = failure
    ok, writer, transport, _ = go(env, [token_reply(refresh=NEW_RT), Reply(b'[{"id":1}]')],
                                  {"rotate_refresh_token": "true"}, store)
    assert ok and len(writer.events) == 1
    assert sent(transport, 1)[2]["authorization"] == "Bearer access-0001"
    lines = [line for line in log_text(env).splitlines() if "could not be saved" in line]
    assert len(lines) == 1 and " ERROR collector my_collector: " in lines[0]
    assert "the new refresh token of the account orders could not be saved to storage/passwords" in lines[0]
    # Only a refusal says what the session lacks.
    assert (auth_core.WRITE_ACCESS in lines[0]) == (failure.status == 403)
    assert ("(HTTP 403)" in lines[0]) == (failure.status == 403)
    assert NEW_RT not in log_text(env)


def test_the_token_can_be_used_in_a_template_and_the_two_secrets_cannot(env):
    ok, _, transport, _ = go(env, [token_reply("access-1"), Reply(b"[]")],
                             {"collect_params": '[{"name":"t","value":"${token}"}]'})
    assert ok and sent(transport, 1)[1].endswith("t=access-1")
    for name in ("client_secret", "refresh_token"):
        params = {"collect_headers": '[{"name":"X-Leak","value":"${secret:%s}"}]' % name}
        ok, _, transport, _ = go(env, [token_reply("access-1")], params, Store(refresh_token=STORED_RT))
        assert not ok
        assert ("collect_headers: the secret %s of an OAuth account is sent with the token request "
                "only; it cannot be used in a template" % name) in log_text(env)
        # Refused with the settings, so not even the token is asked for.
        assert transport.requests == []


def test_a_saved_account_whose_refresh_request_reads_the_client_secret_fails_before_any_request(env):
    """With no refresh token stored the refresh request is never built, so such an account
    used to run."""
    params = {"refresh_grant_params": '[{"name":"k","value":"${secret:client_secret}"}]'}
    ok, _, transport, _ = go(env, [token_reply(), Reply()], params)
    assert not ok and transport.requests == []
    assert ("the account orders is not valid: refresh_grant_params: the secret client_secret of an "
            "OAuth account is sent with the token request only") in log_text(env)


def test_a_named_secret_in_the_token_request_is_sent(env):
    params = {"auth_request_params": '[{"name":"audience","value":"${secret:aud}"}]'}
    store = Store(aud="https://aud.example.test")
    ok, _, transport, _ = go(env, [token_reply(), Reply()], params, store)
    assert ok and ("audience", "https://aud.example.test") in form_of(transport, 0)


class Capture(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())
        if record.exc_info:
            self.messages.append(repr(record.exc_info[1]))


MATERIAL = [CLIENT_SECRET, STORED_RT, NEW_RT, "access-1", "access-2", "Bearer access-1", "Bearer access-2",
            urllib.parse.quote(CLIENT_SECRET)]
SCENARIOS = [
    ("ok", {}, lambda: [token_reply("access-1", refresh=NEW_RT), Reply(b'[{"id":1}]')], {}),
    ("rotation", {"rotate_refresh_token": "true"},
     lambda: [token_reply("access-1", refresh=NEW_RT), Reply(b'[{"id":1}]')], {"refresh_token": STORED_RT}),
    ("rotation write fails", {"rotate_refresh_token": "true"},
     lambda: [token_reply("access-1", refresh=NEW_RT), Reply(b'[{"id":1}]')], {"fail": True}),
    ("refresh refused", {}, lambda: [refusal(401, "invalid_token", STORED_RT + CLIENT_SECRET),
                                     token_reply("access-1"), Reply(b"[]")], {"refresh_token": STORED_RT}),
    ("token refused", {}, lambda: [refusal(401, "invalid_client", CLIENT_SECRET)], {}),
    ("401 twice", {}, lambda: [token_reply("access-1", refresh=STORED_RT), Reply(status=401),
                               token_reply("access-2"), Reply(status=401)], {}),
    ("bad answer", {}, lambda: [Reply(b"junk")], {}),
    ("echoing server", {}, lambda: [token_reply("access-1"),
                                    Reply(json.dumps({"a": "Bearer access-1", "b": CLIENT_SECRET}).encode())], {}),
]


@pytest.mark.parametrize("name,params,answers,held", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_no_log_record_event_or_status_holds_a_secret_or_token(env, name, params, answers, held):
    """A capturing handler placed before the redacting filter fails if any code path formats a
    value into a record (the filter is only the second layer)."""
    capture = Capture()
    rc.log.handlers.insert(0, capture)
    level = rc.log.level
    rc.log.setLevel(logging.DEBUG)
    store = Store(**{k: v for k, v in held.items() if k != "fail"})
    if held.get("fail"):
        store.fail = auth_core.SecretStoreError(403)
    try:
        ok, writer, transport, _ = go(env, answers(), params, store)
    finally:
        rc.log.setLevel(level)
        rc.log.removeHandler(capture)
    assert capture.messages
    blob = "\n".join(capture.messages + [e.data for e in writer.events] + [log_text(env)])
    status = os.path.join(env["checkpoints"], core.status_name("restcollector://my_collector"))
    if os.path.exists(status):
        blob += open(status, encoding="utf-8").read()
    for value in MATERIAL:
        assert value not in blob, (name, value[:8])


def test_the_values_do_not_carry_over_to_the_next_run(env):
    go(env, [token_reply(refresh=NEW_RT), Reply()])
    assert not rc.redactor.active


def test_an_old_refresh_token_does_not_stay_in_the_session_of_the_next_run(env):
    # Two runs of one collector: the second starts from what the store holds, not from memory.
    store = Store()
    go(env, [token_reply(refresh=NEW_RT), Reply()], {"rotate_refresh_token": "true"}, store)
    assert store.values["refresh_token"] == NEW_RT
    _, _, transport, _ = go(env, [token_reply("access-2"), Reply()], {"rotate_refresh_token": "true"}, store)
    assert ("refresh_token", NEW_RT) in form_of(transport, 0)


# ------------------------------------------------- HTTP Basic client authentication

BASIC_CLIENT = {"client_authentication": "basic", "client_id": "cid-1",
                "auth_request_params": "", "refresh_grant_params": ""}


def credential(secret=CLIENT_SECRET):
    return base64.b64encode(("cid-1:%s" % secret).encode()).decode()


def test_a_basic_run_sends_the_credential_in_the_header_not_the_form(env):
    ok, writer, transport, _ = go(env, [token_reply(), Reply(b'[{"id":1}]')], BASIC_CLIENT)
    assert ok and len(writer.events) == 1
    assert sent(transport, 0)[2]["authorization"] == "Basic " + credential()
    assert form_of(transport, 0) == [("grant_type", "client_credentials")]
    # the collect request carries the token, never the client's credential
    assert sent(transport, 1)[2]["authorization"] == "Bearer access-0001"


def test_a_basic_run_refreshes_with_the_header(env):
    ok, _, transport, _ = go(env, [token_reply(), Reply()], BASIC_CLIENT, Store(refresh_token=STORED_RT))
    assert ok and sent(transport, 0)[2]["authorization"] == "Basic " + credential()
    assert form_of(transport, 0) == [("grant_type", "refresh_token"), ("refresh_token", STORED_RT)]


def test_a_basic_refused_refresh_falls_back_to_a_token_request_with_the_header(env):
    ok, _, transport, _ = go(env, [refusal(400), token_reply("access-2"), Reply()], BASIC_CLIENT,
                             Store(refresh_token=STORED_RT))
    assert ok and len(transport.requests) == 3
    assert sent(transport, 1)[2]["authorization"] == "Basic " + credential()
    assert form_of(transport, 1) == [("grant_type", "client_credentials")]


def test_a_401_mid_run_sends_the_client_secret_as_it_is_now(env):
    """The first collect request is refused, and by then the secret has been replaced."""
    store = Store()
    answers = [token_reply("access-1"), Reply(status=401), token_reply("access-2"), Reply(b"[]")]
    transport = Transport(*answers)
    inner = transport.open

    def open_and_replace(request, timeout=None):
        if len(transport.requests) == 1:
            store.values["client_secret"] = "replaced-secret-Z9"
        return inner(request, timeout=timeout)

    transport.open = open_and_replace
    ok, _ = run(env, transport, dict(OAUTH, **BASIC_CLIENT), secrets=store.values, write_secret=store.write)
    assert ok
    assert sent(transport, 0)[2]["authorization"] == "Basic " + credential()
    assert sent(transport, 2)[2]["authorization"] == "Basic " + credential("replaced-secret-Z9")
    text = log_text(env)
    assert "replaced-secret-Z9" not in text and credential("replaced-secret-Z9") not in text


def test_the_credential_is_masked_in_every_spelling_of_its_base64(env):
    secret = "Cs~??~~?-Zq81"
    spelled = b64_spellings("cid-1:%s" % urllib.parse.quote_plus(secret))
    assert len(set(spelled)) == 4
    echo = {"bare": spelled, "header": ["Basic " + one for one in spelled]}
    ok, writer, _, _ = go(env, [token_reply(), Reply(json.dumps(echo).encode())], BASIC_CLIENT,
                          Store(client_secret=secret))
    assert ok and len(writer.events) == 1
    assert json.loads(writer.events[0].data) == {"bare": ["********"] * 4, "header": ["Basic ********"] * 4}


def test_a_basic_refusal_names_the_account_and_the_client_id(env):
    ok, writer, _, _ = go(env, [refusal(401, "invalid_client", credential())], BASIC_CLIENT)
    assert not ok and writer.events == []
    errors = [line for line in log_text(env).splitlines() if " ERROR " in line]
    assert len(errors) == 1
    assert "check the client secret and the Client ID of the account orders" in errors[0]
    assert credential() not in log_text(env) and CLIENT_SECRET not in log_text(env)


@pytest.mark.parametrize("secret", [CLIENT_SECRET, "s p+c:%&\u00e9-secret"])
def test_no_secret_or_credential_is_logged_or_indexed_when_the_server_echoes_the_header(env, secret):
    pair = "cid-1:%s" % urllib.parse.quote_plus(secret)
    header = base64.b64encode(pair.encode()).decode()
    echo = {"header": "Basic " + header, "bare": header, "decoded": pair, "secret": secret}
    capture = Capture()
    rc.log.handlers.insert(0, capture)
    try:
        ok, writer, transport, _ = go(env, [token_reply("access-1"), Reply(json.dumps(echo).encode())],
                                      BASIC_CLIENT, Store(client_secret=secret))
    finally:
        rc.log.removeHandler(capture)
    assert ok and sent(transport, 0)[2]["authorization"] == "Basic " + header
    blob = "\n".join(capture.messages + [e.data for e in writer.events] + [log_text(env)])
    status = os.path.join(env["checkpoints"], core.status_name("restcollector://my_collector"))
    blob += open(status, encoding="utf-8").read()
    assert writer.events and auth_core.MASK in writer.events[0].data
    for value in (secret, header, urllib.parse.quote_plus(secret)):
        assert value not in blob


@pytest.mark.parametrize("client", [{}, BASIC_CLIENT])
@pytest.mark.parametrize("name", ["client_secret", "refresh_token"])
def test_a_stored_secret_that_cannot_be_encoded_is_named_and_nothing_is_sent(env, client, name):
    ok, writer, transport, _ = go(env, [token_reply(), Reply()], client, Store(**{name: "odd\ud800secret-1"}))
    assert not ok and transport.requests == [] and writer.events == []
    text = log_text(env)
    assert "the secret %s of the account orders holds a character that cannot be sent" % name in text
    assert "set it again on the account" in text
    assert "UnicodeEncodeError" not in text and "secret-1" not in text
