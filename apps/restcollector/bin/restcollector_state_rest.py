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

"""REST endpoint /services/restcollector/state: view, change and delete a
collector's saved state.

A thin wrapper, as easyadmin's: validation, the answers and the audit line are
in restcollector_statecore, the KV store calls in restcollector_state. Every
call to splunkd is made with the calling user's own session token, so splunkd's
permissions on the collection decide who may read or write.

This script defines one handler class and nothing else that splunkd could take
for another: splunkd refuses a persistent script with more than one
PersistentServerConnectionApplication subclass.

Must remain valid on Python 3.9 as well as 3.13.
"""

import json
import logging
import logging.handlers
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# The vendored SDK ships in the app's lib/ directory; Splunk does not provide it.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

from splunk.persistconn.application import PersistentServerConnectionApplication  # noqa: E402

import restcollector_auth_core as auth_core  # noqa: E402
import restcollector_core as core  # noqa: E402
import restcollector_state as state_store  # noqa: E402
import restcollector_statecore as statecore  # noqa: E402

logger = logging.getLogger("restcollector.state_endpoint")
LOG_FILE = "restcollector.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
UNEXPECTED = ("The saved state endpoint hit an unexpected error. See restcollector.log on the "
              "search head.")
NO_SESSION = "Sign in to Splunk to read or change a collector's saved state."


def _configure_logging():
    """Log to restcollector.log beside the input's own lines; idempotent."""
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
    uri = server.get("rest_uri") if isinstance(server, dict) else None
    return uri


class StateHandler(PersistentServerConnectionApplication):
    """GET lists a collector's saved state; POST sets or deletes it."""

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
                status, payload = 401, statecore.error_payload(NO_SESSION)
            else:
                uri = management_uri(request)
                if not uri:
                    logger.error("state endpoint: the request carried no server.rest_uri; it "
                                 "holds the keys %s", sorted(request))
                    status, payload = 500, statecore.error_payload(UNEXPECTED)
                else:
                    status, payload = statecore.handle_request(
                        request.get("method"), request.get("query"), request.get("payload"),
                        state_store.make_store(uri, token),
                        runs=state_store.RunMarkers(core.modinput_directory()), user=session.get("user") or "unknown",
                        now=time.time(), log=logger.info)
        except Exception:  # pylint: disable=broad-except
            # Never leak a traceback to the browser; the detail goes to the log.
            logger.exception("Unhandled error in the saved state endpoint")
            status, payload = 500, statecore.error_payload(UNEXPECTED)
        return {"status": status, "payload": json.dumps(payload),
                "headers": {"Content-Type": "application/json"}}
