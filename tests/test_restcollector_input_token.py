"""Whole runs of a collector whose account is a token (a fake transport and secret store): the
header and the body as sent, every page, the discover request, the 401 path, the missing token,
and that the token reaches no log record or event."""
import json
import os
import urllib.parse

from test_restcollector_input import (  # noqa: F401  (env is a fixture)
    FakeTime, Reply, Transport, env, log_text, run, sent, state_file)

API = "https://api.example.test/records"
TOKEN = "tok-Zq81xT/+9"
PLAIN = {"collect_url": API, "authentication": "token", "retry_type": "disabled"}
BODY = dict(PLAIN, token_location="body", collect_method="post_with_body",
            collect_body='{"api_token": "${token|json}"}')


def go(env, answers, params=None, secrets=None, base=PLAIN, **kwargs):
    transport = Transport(*answers)
    ok, writer = run(env, transport, dict(base, **(params or {})),
                     secrets={"api_token": TOKEN} if secrets is None else secrets, **kwargs)
    return ok, writer, transport


class Rotating(dict):
    """A store whose token changes between the first read and the next."""

    def __init__(self, *values):
        super().__init__()
        self.values_to_give, self.reads = list(values), 0

    def get(self, name, default=None):
        if name != "api_token":
            return default
        self.reads += 1
        return self.values_to_give[min(self.reads, len(self.values_to_give)) - 1]


def test_the_token_is_sent_as_a_bearer_header(env):
    ok, writer, transport = go(env, [Reply(b'[{"id":1}]')])
    assert ok and len(writer.events) == 1
    assert sent(transport, 0)[2]["authorization"] == "Bearer " + TOKEN
    assert TOKEN not in log_text(env)


def test_the_token_is_sent_in_the_header_the_account_names(env):
    ok, _, transport = go(env, [Reply()], {"auth_header": "X-API-Key",
                                           "authorize_expression": "${token}"})
    headers = sent(transport, 0)[2]
    assert ok and headers["x-api-key"] == TOKEN and "authorization" not in headers


def test_a_body_token_is_sent_in_the_body_and_in_no_header(env):
    ok, _, transport = go(env, [Reply()], base=BODY)
    method, url, headers, body = sent(transport, 0)
    assert ok and method == "POST" and url == API
    assert json.loads(body) == {"api_token": TOKEN}
    assert "authorization" not in headers
    assert not any(TOKEN in value for value in headers.values())


def test_every_page_of_a_paged_post_keeps_the_body_token(env):
    def records(*ids):
        return Reply(json.dumps({"items": list(ids)}).encode())

    params = {"collect_method": "post", "pagination_type": "offset_limit", "record_limit": "2",
              "data_field": "items",
              "collect_params": '[{"name": "api_token", "value": "${token}"}]'}
    ok, writer, transport = go(env, [records(1, 2), records(3)], params,
                               base=dict(PLAIN, token_location="body"))
    assert ok and len(writer.events) == 3 and len(transport.requests) == 2
    for i in range(2):
        method, url, headers, body = sent(transport, i)
        assert urllib.parse.parse_qs(body)["api_token"] == [TOKEN]
        assert TOKEN not in url and "authorization" not in headers


def test_the_discover_request_of_a_header_account_carries_the_token(env):
    params = {"discover_type": "http_request", "discover_url": API + "/groups",
              "collect_url": API + "/${id}", "discover_item_field": "id"}
    ok, _, transport = go(env, [Reply(b'[{"id":"a"}]'), Reply(b'[{"n":1}]')], params)
    assert ok and len(transport.requests) == 2
    assert [sent(transport, i)[2]["authorization"] for i in range(2)] == ["Bearer " + TOKEN] * 2


def test_a_401_reads_a_rotated_header_token_and_retries_once(env):
    store = Rotating("old-token-AAAA1", "new-token-BBBB2")
    ok, writer, transport = go(env, [Reply(status=401), Reply(b'[{"id":1}]')], secrets=store,
                               fake=FakeTime())
    assert ok and len(writer.events) == 1 and store.reads == 2
    assert [sent(transport, i)[2]["authorization"] for i in range(2)] == [
        "Bearer old-token-AAAA1", "Bearer new-token-BBBB2"]
    assert "AAAA1" not in log_text(env) and "BBBB2" not in log_text(env)


def test_a_401_reads_a_rotated_body_token_and_retries_once(env):
    store = Rotating("old-token-AAAA1", "new-token-BBBB2")
    ok, _, transport = go(env, [Reply(status=401), Reply()], secrets=store, base=BODY)
    assert ok and store.reads == 2
    assert [json.loads(sent(transport, i)[3])["api_token"] for i in range(2)] == [
        "old-token-AAAA1", "new-token-BBBB2"]


def test_a_second_401_ends_the_run_and_the_range_stays(env):
    ok, writer, transport = go(env, [Reply(status=401), Reply(status=401)])
    assert not ok and not writer.events and len(transport.requests) == 2
    text = log_text(env)
    assert ("the server answered HTTP 401 again after signing in again; check the "
            "credentials") in text
    assert TOKEN not in text
    assert not os.path.exists(state_file(env))


def test_a_missing_token_ends_the_run_before_any_request(env):
    ok, _, transport = go(env, [Reply()], secrets={})
    assert not ok and transport.requests == []
    assert ("the account orders has no secret api_token; set it on the account (see the README's "
            "Accounts)") in log_text(env)


def test_a_body_account_whose_collector_sends_no_token_sends_nothing(env):
    ok, _, transport = go(env, [Reply()], {"token_location": "body"})
    assert not ok and transport.requests == []
    assert "collect_method: is get, which sends no body" in log_text(env)


def test_the_token_cannot_be_read_as_a_named_secret_by_a_collector(env):
    params = {"collect_headers": '[{"name": "X-Key", "value": "${secret:api_token}"}]'}
    ok, _, transport = go(env, [Reply()], params)
    assert not ok and transport.requests == []
    assert ("collect_headers: the secret api_token of a token account cannot be used as "
            "${secret:api_token}; use ${token}") in log_text(env)
    assert TOKEN not in log_text(env)


def test_an_api_that_echoes_the_token_leaves_it_in_no_event_or_log(env):
    token = 'tok "q" /+=&-9x'
    echo = {"raw": token, "url": urllib.parse.quote(token, safe=""),
            "form": urllib.parse.quote_plus(token)}
    ok, writer, _ = go(env, [Reply(json.dumps([echo]).encode())], secrets={"api_token": token})
    assert ok and len(writer.events) == 1
    event = json.loads(writer.events[0].data)
    assert event["raw"] == event["url"] == event["form"] == "********"
    assert "-9x" not in writer.events[0].data
    assert token not in log_text(env)
