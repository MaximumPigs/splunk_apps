"""Live tests of the OAuth account type against the owner's mock: /auth/oauth/token gives a token
(and, for a refresh with ?rotate=1, a new refresh token) and /auth/bearer takes it.

The client id and secret come from the environment (see conftest.mock_client) and are never
printed. A refresh token is compared by SHA-256 only, in no message."""
import base64
import hashlib
import json
import time
import urllib.parse

import pytest

from splk.rest import SplunkError

from test_restcollector_live import read_all_logs, wait_for_marker
from conftest import PASSWORDS, secret_path, realm_secrets


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def token_params(client_id):
    return json.dumps([{"name": "grant_type", "value": "client_credentials"},
                       {"name": "client_id", "value": client_id}])


def refresh_params(client_id):
    return json.dumps([{"name": "grant_type", "value": "refresh_token"},
                       {"name": "client_id", "value": client_id}])


def oauth(account, mock_url, mock_client, token_query="", refresh_query="", **more):
    client_id, secret = mock_client
    settings = dict(authentication="oauth", login_url=mock_url + "/auth/oauth/token" + token_query,
                    auth_request_params=token_params(client_id),
                    refresh_grant_params=refresh_params(client_id), client_secret=secret)
    if refresh_query:
        settings["refresh_url"] = mock_url + "/auth/oauth/token" + refresh_query
    settings.update(more)
    return account.create(**settings)


def basic_oauth(account, mock_url, mock_client, refresh_query="", **more):
    """An account that sends the client id and secret as HTTP Basic. The id is in client_id only and
    the request parameters are the defaults, so a token can only come of the header."""
    client_id, secret = mock_client
    settings = dict(authentication="oauth", login_url=mock_url + "/auth/oauth/token",
                    client_authentication="basic", client_id=client_id, client_secret=secret)
    if refresh_query:
        settings["refresh_url"] = mock_url + "/auth/oauth/token" + refresh_query
    settings.update(more)
    return account.create(**settings)


def credential(mock_client):
    """What HTTP Basic sends for the mock's client (RFC 6749, section 2.3.1)."""
    pair = ":".join(urllib.parse.quote_plus(part) for part in mock_client)
    return base64.b64encode(pair.encode("ascii")).decode("ascii")


def stored(splunk, name, field):
    entry = splunk.request("GET", secret_path(name, field))["entry"][0]["content"]
    return entry["clear_password"]


def test_client_credentials_get_a_token_and_the_collector_indexes_the_records(
        collector, events, collector_log, mock_url, mock_client, account, splunk):
    name, answer = oauth(account, mock_url, mock_client)
    assert answer["account"]["client_secret_set"] is True and answer["account"]["refresh_token_set"] is False
    c = collector(collect_url="%s/auth/bearer?total=3" % mock_url, data_field="items", account=name)
    rows = events(c, 3, fields=("id",))
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3]
    assert not [line for line in collector_log(c) if "ERROR" in line]
    # rotation is off: the run wrote nothing back, whatever refresh token the mock returned
    assert realm_secrets(splunk, name) == ["client_secret"]
    assert account.get(name)["account"]["refresh_token_set"] is False


def test_a_rotated_refresh_token_is_saved_and_the_next_run_starts_from_it(
        collector, events, collector_log, mock_url, mock_client, account, splunk):
    name, _ = oauth(account, mock_url, mock_client, refresh_query="?rotate=1", rotate_refresh_token="true")
    c = collector(collect_url="%s/auth/bearer?total=2" % mock_url, data_field="items", account=name,
                  interval="60")
    events(c, 2)
    wait_for_marker(collector_log, c, "saved the new refresh token of the account", timeout=300)
    assert account.get(name)["account"]["refresh_token_set"] is True
    first = digest(stored(splunk, name, "refresh_token"))
    # The second run refreshes with the stored token, and the mock (?rotate=1) returns a new one.
    deadline = time.time() + 300
    while time.time() < deadline and digest(stored(splunk, name, "refresh_token")) == first:
        time.sleep(5)
    assert digest(stored(splunk, name, "refresh_token")) != first, "the second run did not rotate the token"
    lines = collector_log(c)
    assert not [line for line in lines if " ERROR " in line], lines
    assert len([line for line in lines if "saved the new refresh token" in line]) >= 2


def test_a_refused_stored_refresh_token_falls_back_to_the_token_request(
        collector, events, collector_log, mock_url, mock_client, account):
    name, _ = oauth(account, mock_url, mock_client, refresh_token="splktest-not-a-refresh-token-0000")
    c = collector(collect_url="%s/auth/bearer?total=2" % mock_url, data_field="items", account=name)
    events(c, 2)
    lines = collector_log(c)
    assert any("the stored refresh token of the account %s was refused (HTTP 401, invalid_token)" % name in line
               for line in lines), lines
    assert "splktest-not-a-refresh-token-0000" not in "\n".join(lines)


def test_a_token_that_expires_during_the_run_is_refreshed_and_the_request_retried(
        collector, events, collector_log, mock_url, mock_client, account):
    """The token lives 1 s (?ttl=1) and the discover request takes 2 s, so the collect request is
    answered 401 token_expired: the run refreshes (a 300 s token) and retries it once."""
    # The refresh goes to refresh_url (login_url would hand out another 0-1 s token that can be
    # expired again when the retry arrives), so give it its own long-lived token.
    name, _ = oauth(account, mock_url, mock_client, token_query="?ttl=1", refresh_query="?ttl=300")
    c = collector(discover_type="http_request", discover_url="%s/delay/2?total=1" % mock_url,
                  discover_data_field="items",
                  collect_url="%s/auth/bearer?total=2&group=${id|urlencode}" % mock_url,
                  data_field="items", account=name)
    events(c, 2)
    lines = wait_for_marker(collector_log, c, "a request was answered HTTP 401; got a new token", timeout=120)
    assert any("(with the refresh token)" in line for line in lines), lines


def test_a_wrong_client_secret_is_one_clear_error_and_no_secret_is_logged_or_indexed(
        collector, collector_log, mock_url, mock_client, account, search, target, splunk):
    name, _ = oauth(account, mock_url, mock_client, client_secret="wrong-client-secret-0000")
    c = collector(collect_url="%s/auth/bearer?total=3" % mock_url, data_field="items", account=name)
    lines = collector_log(c, wait=150)
    assert lines and "ERROR" in lines[0] and "invalid_client" in lines[0] and name in lines[0]
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    assert rows[0]["count"] == "0"
    everything = "\n".join(lines) + read_all_logs(search)
    assert "wrong-client-secret-0000" not in everything


@pytest.mark.parametrize("method", ["post", "basic"])
def test_no_secret_or_token_is_in_the_index_the_logs_or_the_conf(
        collector, events, mock_url, mock_client, account, search, target, splunk, method):
    """/echo reflects the request, so the Authorization header would show a token: it is masked.
    Neither the client secret nor a refresh token is anywhere Splunk keeps text but storage/passwords."""
    client_id, secret = mock_client
    make = oauth if method == "post" else basic_oauth
    name, _ = make(account, mock_url, mock_client, refresh_query="?rotate=1", rotate_refresh_token="true",
                   refresh_token="splktest-refresh-token-seed-0001")
    c = collector(collect_url="%s/echo" % mock_url, data_field="headers", account=name)
    (row,) = events(c, 1)
    assert json.loads(row["_raw"])["authorization"] == "********"
    deadline = time.time() + 120
    while time.time() < deadline and stored(splunk, name, "refresh_token") == "splktest-refresh-token-seed-0001":
        time.sleep(5)
    refresh = stored(splunk, name, "refresh_token")
    everything = "\n".join(r["_raw"] for r in search(
        'search index=%s source="%s" | table _raw' % (target.test_index, c.source), earliest="-1h", latest="+1d"))
    everything += read_all_logs(search)
    for path in ("/servicesNS/-/-/configs/conf-inputs", "/servicesNS/-/-/data/inputs/restcollector",
                 "/servicesNS/nobody/restcollector/configs/conf-restcollector_accounts",
                 "/servicesNS/nobody/restcollector/configs/conf-passwords"):
        everything += json.dumps(splunk.request("GET", path, {"count": 0}))
    for value in (secret, refresh, "splktest-refresh-token-seed-0001", credential(mock_client)):
        assert value not in everything
    assert name in everything


def test_the_endpoint_keeps_the_refresh_token_across_saves_and_drops_it_with_the_server(
        mock_url, mock_client, account, splunk):
    name, _ = oauth(account, mock_url, mock_client, refresh_token="splktest-refresh-token-seed-0002")
    answer = account.update(name, authentication="oauth", login_url=mock_url + "/auth/oauth/token",
                            token_attribute="access_token")
    assert answer["account"]["refresh_token_set"] is True and answer["account"]["client_secret_set"] is True
    assert "splktest-refresh-token-seed-0002" not in json.dumps(answer)
    assert realm_secrets(splunk, name) == ["client_secret", "refresh_token"]
    answer = account.update(name, authentication="oauth", login_url=mock_url + "/auth/oauth/token?other=1")
    assert answer["account"]["refresh_token_set"] is False and answer["account"]["client_secret_set"] is True
    assert realm_secrets(splunk, name) == ["client_secret"]


def test_a_revoked_refresh_token_is_deleted_through_the_endpoint_and_no_refresh_is_tried(
        collector, events, collector_log, mock_url, mock_client, account, splunk):
    """With the token gone a run goes straight to the token request: no refusal, no WARNING
    (test_a_refused_stored_refresh_token_falls_back_to_the_token_request shows the one there is
    while it is stored)."""
    name, _ = oauth(account, mock_url, mock_client, refresh_token="splktest-not-a-refresh-token-0003")
    assert realm_secrets(splunk, name) == ["client_secret", "refresh_token"]
    # An update replaces the settings, so they are all sent again; the client secret is kept.
    client_id, _secret = mock_client
    settings = dict(authentication="oauth", login_url=mock_url + "/auth/oauth/token",
                    auth_request_params=token_params(client_id), refresh_grant_params=refresh_params(client_id))
    # A top-level null keeps the token, and setting it while deleting it is refused.
    answer = account.update(name, refresh_token=None, **settings)
    assert answer["account"]["refresh_token_set"] is True
    with pytest.raises(SplunkError) as refused:
        account.update(name, refresh_token="splktest-another-0004", secrets={"refresh_token": None}, **settings)
    assert refused.value.status == 400
    assert "both set and deleted" in json.loads(refused.value.body)["messages"][0]["text"]
    assert realm_secrets(splunk, name) == ["client_secret", "refresh_token"]
    answer = account.update(name, secrets={"refresh_token": None}, **settings)
    assert answer["account"]["refresh_token_set"] is False and answer["account"]["client_secret_set"] is True
    assert realm_secrets(splunk, name) == ["client_secret"]
    # Again, on an account that holds none: accepted, and nothing changes.
    answer = account.update(name, secrets={"refresh_token": None}, **settings)
    assert answer["account"]["refresh_token_set"] is False
    assert realm_secrets(splunk, name) == ["client_secret"]
    c = collector(collect_url="%s/auth/bearer?total=2" % mock_url, data_field="items", account=name)
    events(c, 2)
    lines = collector_log(c)
    assert not [line for line in lines if "was refused" in line or " ERROR " in line], lines


# ------------------------------------------------- HTTP Basic client authentication
# The mock takes the header for a token and for a refresh. It does not refuse a wrong secret on a
# refresh, and lets the header win over form fields, so what a request leaves out is held by the
# unit tests, not here.

def test_http_basic_gets_a_token_and_the_collector_indexes_the_records(
        collector, events, collector_log, mock_url, mock_client, account):
    name, answer = basic_oauth(account, mock_url, mock_client)
    assert answer["account"]["client_authentication"] == "basic"
    assert answer["account"]["client_id"] == mock_client[0]
    c = collector(collect_url="%s/auth/bearer?total=3" % mock_url, data_field="items", account=name)
    rows = events(c, 3, fields=("id",))
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3]
    assert not [line for line in collector_log(c) if "ERROR" in line]


def test_http_basic_refreshes_with_the_stored_token(
        collector, events, collector_log, mock_url, mock_client, account, splunk):
    name, _ = basic_oauth(account, mock_url, mock_client, refresh_query="?rotate=1",
                          rotate_refresh_token="true")
    c = collector(collect_url="%s/auth/bearer?total=2" % mock_url, data_field="items", account=name,
                  interval="60")
    events(c, 2)
    wait_for_marker(collector_log, c, "saved the new refresh token of the account", timeout=300)
    first = digest(stored(splunk, name, "refresh_token"))
    deadline = time.time() + 300
    while time.time() < deadline and digest(stored(splunk, name, "refresh_token")) == first:
        time.sleep(5)
    assert digest(stored(splunk, name, "refresh_token")) != first, "the second run did not rotate the token"
    lines = collector_log(c)
    # A refresh the server refused would fall back to a token request with a WARNING.
    assert not [line for line in lines if " ERROR " in line or "was refused" in line], lines


def test_http_basic_with_a_wrong_secret_is_one_clear_error_and_nothing_is_logged_of_it(
        collector, collector_log, mock_url, mock_client, account, search, target):
    wrong = "wrong-client-secret-0001"
    name, _ = basic_oauth(account, mock_url, mock_client, client_secret=wrong)
    c = collector(collect_url="%s/auth/bearer?total=3" % mock_url, data_field="items", account=name)
    lines = collector_log(c, wait=150)
    errors = [line for line in lines if " ERROR " in line]
    assert errors and "invalid_client" in errors[0], lines
    assert "check the client secret and the Client ID of the account %s" % name in errors[0], lines
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    assert rows[0]["count"] == "0"
    everything = "\n".join(lines) + read_all_logs(search)
    assert wrong not in everything and credential((mock_client[0], wrong)) not in everything


# ------------------------------------------------- what the write-back needs

def probe_write(client, name, field="refresh_token", value="splktest-write-probe-0001"):
    """POST a secret of the account's realm with ``client``'s own session: the HTTP status."""
    try:
        client.request("POST", PASSWORDS, {"name": field, "realm": "restcollector_account_" + name,
                                            "password": value})
    except SplunkError as exc:
        return exc.status
    return 201


@pytest.mark.parametrize("capabilities", [
    ["edit_storage_passwords"], ["edit_storage_passwords", "list_storage_passwords"], ["admin_all_objects"]],
    ids=lambda caps: "+".join(caps))
def test_a_role_with_one_capability_only_cannot_write_this_apps_secrets(
        capabilities, splunk, sandbox, account, mock_url, mock_client):
    """The write-back needs more than the storage capabilities: the app's [passwords] write access is
    admin and sc_admin (default.meta), so a role that holds edit_storage_passwords, or
    admin_all_objects, but not both is refused."""
    name, _ = oauth(account, mock_url, mock_client)
    role = sandbox.create_role(label="rc_writer", imported_roles="user")
    splunk.request("POST", "/services/authorization/roles/%s" % role, {"capabilities": capabilities})
    user, password = sandbox.create_user(roles=[role], label="rc_writer")
    status = probe_write(splunk.as_user(user, password), name)
    assert status in (401, 403, 404), status
    assert realm_secrets(splunk, name) == ["client_secret"]


def test_a_role_with_admin_all_objects_and_edit_storage_passwords_can_write_this_apps_secrets(
        splunk, sandbox, account, mock_url, mock_client):
    """Observed on the dev Splunk: admin_all_objects passes the app's ACL and edit_storage_passwords
    allows the write, so the pair is enough without the admin or sc_admin role."""
    name, _ = oauth(account, mock_url, mock_client)
    role = sandbox.create_role(label="rc_writer", imported_roles="user")
    splunk.request("POST", "/services/authorization/roles/%s" % role,
                   {"capabilities": ["admin_all_objects", "edit_storage_passwords", "list_storage_passwords"]})
    user, password = sandbox.create_user(roles=[role], label="rc_writer")
    assert probe_write(splunk.as_user(user, password), name) in (200, 201)
    assert realm_secrets(splunk, name) == ["client_secret", "refresh_token"]


def test_an_admin_session_can_write_the_secret(splunk, account, mock_url, mock_client):
    name, _ = oauth(account, mock_url, mock_client)
    assert probe_write(splunk, name) in (200, 201)
    assert realm_secrets(splunk, name) == ["client_secret", "refresh_token"]
