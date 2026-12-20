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

"""REST endpoint /services/restcollector/collectors: list the collectors the
caller can see, read one for the form, and create, update, enable, disable, delete or
clone one (the Inputs page).

A thin wrapper, as the accounts endpoint: validation, the answers and the audit
line are in restcollector_collectorscore, the calls to splunkd in
restcollector_collectors. Every call to splunkd is made with the calling user's
own session token, so splunkd's permissions decide who may do what. A row never
carries a URL, only its host.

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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# The vendored SDK ships in the app's lib/ directory; Splunk does not provide it.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

from splunk.persistconn.application import PersistentServerConnectionApplication  # noqa: E402

import restcollector_auth_core as auth_core  # noqa: E402
import restcollector_collectors as collector_store  # noqa: E402
import restcollector_collectorscore as collectorscore  # noqa: E402
import restcollector_statecore as statecore  # noqa: E402

logger = logging.getLogger("restcollector.collectors_endpoint")
LOG_FILE = "restcollector.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
UNEXPECTED = ("The collectors endpoint hit an unexpected error. See restcollector.log on the "
              "search head.")


def _configure_logging():
    """Log to restcollector.log beside the input's own lines; idempotent. The
    endpoints' audit lines are always written at INFO, whatever the input's
    log level is."""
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
    """Where the input keeps its checkpoints and last-run records."""
    return os.path.join(os.environ.get("SPLUNK_HOME", ""), "var", "lib", "splunk", "modinputs",
                        "restcollector")


class CollectorsHandler(PersistentServerConnectionApplication):
    """GET lists collectors; POST enables, disables, deletes or clones one."""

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
                status, payload = 401, statecore.error_payload(collectorscore.NO_SESSION)
            else:
                uri = management_uri(request)
                if not uri:
                    logger.error("collectors endpoint: the request carried no server.rest_uri; it "
                                 "holds the keys %s", sorted(request))
                    status, payload = 500, statecore.error_payload(UNEXPECTED)
                else:
                    status, payload = collectorscore.handle_request(
                        request.get("method"), request.get("payload"),
                        collector_store.make_collectors(uri, token),
                        collector_store.LastRuns(status_directory()),
                        user=session.get("user") or "unknown", log=logger.info,
                        query=statecore.query_dict(request.get("query")))
        except Exception as exc:  # pylint: disable=broad-except
            # Never leak a traceback to the browser. The log gets the kind of
            # error only.
            logger.error("Unhandled error in the collectors endpoint: %s", type(exc).__name__)
            status, payload = 500, statecore.error_payload(UNEXPECTED)
        return {"status": status, "payload": json.dumps(payload),
                "headers": {"Content-Type": "application/json"}}
