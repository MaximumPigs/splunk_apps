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

"""Where the app logs: one set-up for the modular input and every REST endpoint, all of which
write to restcollector.log.

No splunklib import. Must remain valid on Python 3.9 as well as 3.13.
"""

import logging
import logging.handlers
import os
import sys

import restcollector_auth_core as auth_core

LOG_FILE = "restcollector.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"


def make_handler(redactor, log_dir=None):
    """The handler that writes to restcollector.log under var/log/splunk (searchable in
    _internal), masking what ``redactor`` holds. Falls back to stderr (which splunkd.log
    collects) when the file cannot be opened, so a failure is never silent."""
    if log_dir is None:
        log_dir = os.path.join(os.environ.get("SPLUNK_HOME", ""), "var", "log", "splunk")
    try:
        # errors: an unpaired surrogate (JSON and settings can hold one) has no UTF-8 bytes, and
        # logging drops the whole record when a write fails; this writes it as \ud800 instead.
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(log_dir, LOG_FILE), maxBytes=5 * 1024 * 1024, backupCount=2,
            encoding="utf-8", errors="backslashreplace")
    except OSError:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(auth_core.RedactingFilter(redactor))
    return handler


def configure_endpoint(logger):
    """Log a REST endpoint's lines beside the input's own; idempotent. Audit lines are always
    written at INFO, whatever the input's log level is."""
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(make_handler(auth_core.Redactor()))
