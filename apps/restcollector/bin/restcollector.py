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

"""The restcollector modular input: calls one HTTPS URL on a schedule and
indexes one event per record.

A thin splunklib wrapper. Settings, requests and records are in
restcollector_core; the HTTP call is in restcollector_http. Both import
nothing from splunklib so they are unit tested without Splunk.

Must remain valid on Python 3.9 as well as 3.13 (python.required in
default/inputs.conf): no match statements, no "X | Y" annotations.
"""

import logging
import logging.handlers
import os
import sys
import time

# The vendored SDK ships in the app's lib/ directory; Splunk does not provide
# splunklib to apps, so the path is set up before it is imported.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

from splunklib.modularinput import Argument, Event, Scheme, Script  # noqa: E402

import restcollector_core as core  # noqa: E402
import restcollector_http as http  # noqa: E402

LOGGER_NAME = "restcollector"
LOG_FILE = "restcollector.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"

log = logging.getLogger(LOGGER_NAME)


def setup_logging(log_dir=None):
    """Log to the app's own file under var/log/splunk (searchable in _internal).

    Idempotent: a repeated call replaces the handler rather than adding one.
    Falls back to stderr (which splunkd.log collects) when the file cannot be
    opened, so a failed run is never silent.
    """
    for handler in list(log.handlers):
        log.removeHandler(handler)
        handler.close()
    log.setLevel(logging.INFO)
    log.propagate = False
    if log_dir is None:
        log_dir = os.path.join(os.environ.get("SPLUNK_HOME", ""), "var", "log", "splunk")
    try:
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(log_dir, LOG_FILE), maxBytes=5 * 1024 * 1024, backupCount=2,
            encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    log.addHandler(handler)


# ------------------------------------------------------------- checkpoint

def read_state(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return core.decode_state(handle.read(4096))
    except (OSError, UnicodeDecodeError):
        return None


def save_state(path, latest):
    """Write the range end atomically: a crash leaves the old file or the new one."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(core.encode_state(latest))
    os.replace(temporary, path)


# -------------------------------------------------------------- one run

def collect(stanza, params, checkpoint_dir, writer, opener=None, now=None, flush=None):
    """One run of one collector. Returns True when it succeeded.

    Never raises: the SDK would write ``str(exception)`` (and a traceback) to
    splunkd.log, and an exception's text can hold the URL.
    """
    name = core.display_name(stanza)
    started = time.monotonic()
    try:
        settings = core.parse_settings(params)
        path = os.path.join(checkpoint_dir, core.checkpoint_name(stanza))
        now = int(time.time()) if now is None else int(now)
        previous = read_state(path)
        if previous is not None and not core.usable_previous(previous, now):
            log.warning("collector %s: the saved time range is not usable; "
                        "covering one interval instead", name)
            previous = None
        earliest, latest = core.time_range(previous, now, settings.interval)
        prepared = core.build_request(settings, earliest, latest)
        response = http.fetch(prepared, settings.timeout, opener)
        # An iterator: each record is serialised just before it is written,
        # so only one serialised copy is held at a time.
        records = core.iter_records(response.body, response.content_type,
                                    settings.data_field)
        response = None
        count = 0
        for record in records:
            writer.write_event(Event(data=record, stanza=stanza, time=str(latest)))
            count += 1
        # The events are flushed before the range moves on, so a crash can
        # repeat a window but never lose one.
        (flush or sys.stdout.flush)()
        save_state(path, latest)
        log.info("collector %s: %s %d records in %.1f s", name, prepared.method,
                 count, time.monotonic() - started)
        return True
    except Exception as exc:  # noqa: BLE001 - every failure is logged, none escapes
        log.error("collector %s: failed: %s", name, core.describe_error(exc))
        return False


class RestCollector(Script):
    def get_scheme(self):
        scheme = Scheme("REST API collector")
        scheme.description = ("Calls one HTTPS URL on a schedule and indexes one event per "
                              "record of the response.")
        scheme.use_external_validation = True
        scheme.use_single_instance = False
        text = Argument.data_type_string
        for name, title, description, required in (
            ("collect_url", "URL (collect_url)", "The https:// URL to call. ${...} templates (for example "
             "${earliest|iso8601}) are replaced on each run; see the README. Required; plain http is "
             "refused.", True),
            ("collect_method", "Method (collect_method)", "get (default), post (parameters in the body), "
             "post_with_body (collect_body as the body) or other (the verb in collect_verb).",
             False),
            ("collect_verb", "Verb (collect_verb)", "The HTTP verb when the method is other: GET, POST, PUT, "
             "PATCH, DELETE or OPTIONS.", False),
            ("collect_body", "Request body (collect_body)", "The body for post_with_body and other. "
             "${...} templates are replaced on each run. Up to 65536 characters.", False),
            ("collect_params", "Parameters (collect_params)", 'A JSON array of {"name": "...", "value": "..."} '
             "objects sent as request parameters; ${...} templates are replaced on each run, and "
             "a value that comes out empty is not sent. A name already in the URL keeps the "
             "URL's value.", False),
            ("collect_headers", "Headers (collect_headers)", 'A JSON array of {"name": "...", "value": "..."} '
             "objects sent as request headers; ${...} templates in a value are replaced on each "
             "run, and a value that comes out empty is not sent. Authorization, "
             "Proxy-Authorization and Cookie are refused.", False),
            ("request_timeout", "Timeout in seconds (request_timeout)", "Seconds to wait for the server, 1 to "
             "300. Default 30.", False),
            ("data_field", "Records field (data_field)", "The key, as a dotted path (for example data.items), "
             "that holds the records. Blank: the body itself is the array or the single "
             "record.", False),
        ):
            scheme.add_argument(Argument(name, title=title, description=description,
                                         data_type=text, required_on_create=required,
                                         required_on_edit=False))
        return scheme

    def validate_input(self, definition):
        setup_logging()
        try:
            core.parse_settings(definition.parameters)
        except core.SettingError as exc:
            # Named like every other line, so the log says which collector it was.
            log.error("collector %s: validation refused it: %s",
                      core.display_name(definition.metadata.get("name") or ""), exc)
            # splunkd shows this text to the person saving the input.
            raise ValueError(str(exc))

    def stream_events(self, inputs, ew):
        setup_logging()
        checkpoint_dir = inputs.metadata.get("checkpoint_dir") or os.path.join(
            os.environ.get("SPLUNK_HOME", ""), "var", "lib", "splunk", "modinputs", "restcollector")
        for stanza, params in inputs.inputs.items():
            collect(stanza, params, checkpoint_dir, ew)


if __name__ == "__main__":
    sys.exit(RestCollector().run(sys.argv))
