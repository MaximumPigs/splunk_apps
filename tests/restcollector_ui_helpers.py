"""Names and small helpers shared by restcollector's UI tests (tests/ui/restcollector).

Kept beside the tests rather than in a conftest so the test files can import them by a name no
other conftest shares.
"""

import json
import urllib.parse

APP = "restcollector"
SCHEME = "restcollector"
ACCOUNTS = "/services/restcollector/accounts"
PASSWORDS = "/servicesNS/nobody/%s/storage/passwords" % APP
ACCOUNT_CONF = "/servicesNS/nobody/%s/configs/conf-restcollector_accounts" % APP
INPUTS = "/servicesNS/nobody/%s/data/inputs/%s" % (APP, SCHEME)
REALM_PREFIX = "restcollector_account_"


def error_answer(status, text):
    """The arguments of ``route.fulfill`` for an answer in splunkd's own error shape."""
    return {"status": status, "content_type": "application/json",
            "body": json.dumps({"messages": [{"type": "ERROR", "text": text}]})}


def is_disabled(content):
    """Whether a collector's content says it is disabled (splunkd answers 1, "1", true or "true")."""
    return str(content.get("disabled")).strip().lower() in ("1", "true")


def input_content(client, stanza):
    """The collector as splunkd holds it, or None when it does not exist."""
    from splk.rest import SplunkError
    try:
        answer = client.request("GET", "%s/%s" % (INPUTS, urllib.parse.quote(stanza, safe="")))
    except SplunkError as exc:
        if exc.status == 404:
            return None
        raise
    return answer["entry"][0]["content"]
