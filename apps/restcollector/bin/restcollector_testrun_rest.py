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

"""REST endpoint /services/restcollector/testrun: POST tries a collector (saved, or the settings
of a form not saved yet) and answers with what was sent and received, redacted, without indexing
anything.

A thin wrapper, as the other endpoints: the checks and the answer are in
restcollector_testruncore, the run in restcollector_testrun. Every call to splunkd is made with
the calling user's own session token, so splunkd's permissions decide what may be read, and only
the roles that may change collectors are let through at all.

This script defines one handler class and nothing else that splunkd could take for another:
splunkd refuses a persistent script with more than one PersistentServerConnectionApplication
subclass.

Must remain valid on Python 3.9 as well as 3.13.
"""

import json
import logging
import logging.handlers
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# The vendored SDK ships in the app's lib/ directory; Splunk does not provide it.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

from splunk.persistconn.application import PersistentServerConnectionApplication  # noqa: E402

import restcollector_accounts as accounts  # noqa: E402
import restcollector_auth_core as auth_core  # noqa: E402
import restcollector_collectors as collector_store  # noqa: E402
import restcollector_core as core  # noqa: E402
import restcollector_secrets as secrets  # noqa: E402
import restcollector_state as state_store  # noqa: E402
import restcollector_statecore as statecore  # noqa: E402
import restcollector_testrun as testrun  # noqa: E402
import restcollector_testruncore as testcore  # noqa: E402

logger = logging.getLogger("restcollector.testrun_endpoint")
LOG_FILE = "restcollector.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
UNEXPECTED = ("The test run hit an unexpected error. See restcollector.log on the search head.")


def _configure_logging():
    """Log to restcollector.log beside the input's own lines; idempotent. The audit line is
    written at INFO whatever the input's log level is."""
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    logger.propagate = False
    log_dir = os.path.join(os.environ.get("SPLUNK_HOME", ""), "var", "log", "splunk")
    try:
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(log_dir, LOG_FILE), maxBytes=5 * 1024 * 1024, backupCount=2,
            encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(auth_core.RedactingFilter(auth_core.Redactor()))
    logger.addHandler(handler)


def management_uri(request):
    """The management URL from the request splunkd hands the handler."""
    server = request.get("server") or {}
    return server.get("rest_uri") if isinstance(server, dict) else None


def status_directory():
    """Where the input keeps its checkpoints; a test only reads the one of a saved collector."""
    return os.path.join(os.environ.get("SPLUNK_HOME", ""), "var", "lib", "splunk", "modinputs",
                        "restcollector")


def _previous(name):
    """The range end the saved collector's next run starts from, or None. Read only."""
    if name is None:
        return None
    path = os.path.join(status_directory(), core.checkpoint_name(collector_store.STANZA_PREFIX + name))
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return core.decode_state(handle.read(4096))
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def make_runner(uri, token):
    """``run(name, settings, earliest, latest)`` for the testrun core, with the caller's session."""
    def run(name, values, earliest, latest):
        account = (values.get("account") or "").strip()
        stanza = collector_store.STANZA_PREFIX + name if name is not None else None
        secret_names = []
        if account:
            account_store = accounts.make_accounts(uri, token)
            secret_names = account_store.secret_names

        def list_secrets():
            return secret_names(account)

        return testrun.run_test(
            stanza, values, earliest, latest,
            accounts.make_account_reader(uri, token),
            secrets.make_reader(uri, token, account) if account else None,
            list_secrets, secrets.make_writer(uri, token, account) if account else None,
            lambda: state_store.make_store(uri, token), _previous(name))
    return run


class RunTestHandler(PersistentServerConnectionApplication):
    """POST tests one collector."""

    def __init__(self, command_line, command_arg):
        PersistentServerConnectionApplication.__init__(self)
        _configure_logging()

    def handle(self, in_string):
        try:
            if isinstance(in_string, bytes):
                in_string = in_string.decode("utf-8", "replace")
            request = json.loads(in_string)
            session = request.get("session") or {}
            token = session.get("authtoken")
            if not token:
                status, payload = 401, statecore.error_payload(testcore.NO_SESSION)
            else:
                uri = management_uri(request)
                if not uri:
                    logger.error("testrun endpoint: the request carried no server.rest_uri; it "
                                 "holds the keys %s", sorted(request))
                    status, payload = 500, statecore.error_payload(UNEXPECTED)
                else:
                    status, payload = testcore.handle_request(
                        request.get("method"), request.get("payload"),
                        collector_store.make_collectors(uri, token), make_runner(uri, token),
                        user=session.get("user") or "unknown", log=logger.info)
        except Exception as exc:  # pylint: disable=broad-except
            # Never leak a traceback to the browser. The log gets the kind of error only.
            logger.error("Unhandled error in the testrun endpoint: %s", type(exc).__name__)
            status, payload = 500, statecore.error_payload(UNEXPECTED)
        return {"status": status, "payload": json.dumps(payload),
                "headers": {"Content-Type": "application/json"}}
