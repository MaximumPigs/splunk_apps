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

"""The restcollector modular input: calls one HTTPS URL on a schedule, follows
its pages and indexes one event per record.

A thin splunklib wrapper. Settings, requests and records are in
restcollector_core, paging in restcollector_paginationcore; the HTTP call is
in restcollector_http. They import nothing from splunklib so they are unit
tested without Splunk.

Must remain valid on Python 3.9 as well as 3.13 (python.required in
default/inputs.conf): no match statements, no "X | Y" annotations.
"""

import logging
import logging.handlers
import os
import sys
import time
import urllib.parse

# The vendored SDK ships in the app's lib/ directory; Splunk does not provide
# splunklib to apps, so the path is set up before it is imported.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

from splunklib.modularinput import Argument, Event, Scheme, Script  # noqa: E402

import restcollector_auth_core as auth_core  # noqa: E402
import restcollector_core as core  # noqa: E402
import restcollector_http as http  # noqa: E402
import restcollector_paginationcore as paging  # noqa: E402
import restcollector_secrets as secrets  # noqa: E402

LOGGER_NAME = "restcollector"
LOG_FILE = "restcollector.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"

log = logging.getLogger(LOGGER_NAME)
# Every secret and token of the run in progress. Cleared when a run starts and
# ends, so one collector's values never mask (or outlive into) another's.
redactor = auth_core.Redactor()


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
    handler.addFilter(auth_core.RedactingFilter(redactor))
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

def _first_pairs(prepared, settings):
    """The name/value pairs the first request sent, to seed the repeat guard."""
    pairs = urllib.parse.parse_qsl(urllib.parse.urlsplit(prepared.url).query,
                                   keep_blank_values=True)
    if settings.method == "post" and prepared.body:
        pairs += urllib.parse.parse_qsl(prepared.body.decode("utf-8", "replace"),
                                        keep_blank_values=True)
    return pairs


def collect(stanza, params, checkpoint_dir, writer, opener=None, now=None, flush=None,
            read_secret=None):
    """One run of one collector. Returns True when it succeeded.

    ``read_secret(name)`` returns a stored secret or None; it is called only
    when the run needs one.

    Never raises: the SDK would write ``str(exception)`` (and a traceback) to
    splunkd.log, and an exception's text can hold the URL.

    Events are written and flushed page by page. A failure part-way keeps the
    pages already indexed and does not move the range, so the next run covers
    it again: a window may be repeated but is never lost.
    """
    name = core.display_name(stanza)
    started = time.monotonic()
    page_number = 0
    paginating = False
    redactor.clear()
    try:
        settings = core.parse_settings(params)
        pagination = paging.parse_pagination(params)
        paginating = pagination.type != "none"
        auth = auth_core.parse_auth(params, settings)
        timeout = settings.timeout

        def send(prepared, setting="collect_url", cap=core.MAX_RESPONSE_BYTES):
            return http.fetch(prepared, timeout, opener, cap=cap, setting=setting)

        def unreadable(_name):
            raise auth_core.SecretStoreError(0)

        session = auth_core.AuthSession(auth, stanza, read_secret or unreadable, send, redactor)
        session.start()
        path = os.path.join(checkpoint_dir, core.checkpoint_name(stanza))
        now = int(time.time()) if now is None else int(now)
        previous = read_state(path)
        if previous is not None and not core.usable_previous(previous, now):
            log.warning("collector %s: the saved time range is not usable; "
                        "covering one interval instead", name)
            previous = None
        earliest, latest = core.time_range(previous, now, settings.interval)
        page = paging.first_page(pagination)
        pager = None
        count = 0
        while True:
            built = []

            def build(context, page=page):
                built[:] = [core.build_request(settings, earliest, latest, page, context)]
                return built[0]

            # Counted before the request, so a failure names the page it was on.
            page_number += 1
            # A 401 on any page signs in again and retries that page once.
            response = auth_core.send_with_auth(session, build, send)
            prepared = built[0]
            if paginating and pager is None:
                pager = paging.Pager(pagination, prepared.url, _first_pairs(prepared, settings))
            parsed = core.parse_body(response.body, response.content_type)
            headers = response.headers
            response = None
            # An iterator: each record is serialised just before it is written,
            # so only one serialised copy is held at a time.
            records = core.iter_records_from(parsed, settings.data_field)
            page_count = 0
            for record in records:
                writer.write_event(Event(data=redactor.redact(record), stanza=stanza,
                                         time=str(latest)))
                page_count += 1
            count += page_count
            # Flushed per page, so page 1 is indexed before page 2 is asked
            # for, and before the range moves on (a crash can repeat a window
            # but never lose one).
            (flush or sys.stdout.flush)()
            if pager is None:
                break
            step = pager.advance(prepared.url, parsed.data if parsed.is_json else None,
                                 headers, page_count)
            parsed = headers = records = None
            if isinstance(step, paging.Stop):
                if step.warning:
                    log.warning("collector %s: %s", name, step.reason)
                break
            page = step
        save_state(path, latest)
        pages = ", %d page%s" % (page_number, "" if page_number == 1 else "s") if paginating else ""
        log.info("collector %s: %s %d records%s in %.1f s", name, prepared.method,
                 count, pages, time.monotonic() - started)
        return True
    except Exception as exc:  # noqa: BLE001 - every failure is logged, none escapes
        where = "failed on page %d" % page_number if paginating and page_number else "failed"
        log.error("collector %s: %s: %s", name, where, core.describe_error(exc))
        return False
    finally:
        redactor.clear()


class RestCollector(Script):
    def get_scheme(self):
        scheme = Scheme("REST API collector")
        scheme.description = ("Calls an HTTPS URL on a schedule, follows its pages and "
                              "indexes one event per record of the response.")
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
             "run, and a value that comes out empty is not sent. Authorization is accepted only "
             "with a ${secret:<name>} in its value; Proxy-Authorization and Cookie are "
             "refused.", False),
            ("authentication", "Authentication (authentication)", "none (default), basic (username "
             "and the password stored as <collector>.password) or login (sign in once per run at "
             "login_url, then send the token). Secrets live in storage/passwords; see the "
             "README.", False),
            ("username", "User name (username)", "Used by basic and login. For basic it must not "
             "contain a colon. Store the password in storage/passwords with realm restcollector "
             "and the name <collector>.password; see the README.", False),
            ("login_url", "Sign-in URL (login_url)", "Used by login. The https:// URL the sign-in "
             "request is POSTed to; it takes no ${...} placeholders. Required for login.", False),
            ("login_body", "Sign-in body (login_body)", "Used by login. The body of the sign-in "
             "request; ${username} and ${password} are replaced. Default: "
             "username=${username|urlencode}&password=${password|urlencode}. A body starting "
             "with { or [ is sent as JSON, any other as a form.", False),
            ("token_from_header", "Token header (token_from_header)", "Used by login. The response "
             "header that holds the token. Set this or token_attribute; with neither, the whole "
             "response body is the token.", False),
            ("token_attribute", "Token attribute (token_attribute)", "Used by login. The dotted path "
             "(for example data.token) of the token in a JSON sign-in response. Set this or "
             "token_from_header.", False),
            ("auth_header", "Token header name (auth_header)", "Used by login. The request header "
             "that carries the token. Default: Authorization.", False),
            ("authorize_expression", "Token value (authorize_expression)", "Used by login. The header "
             "value; ${token} is replaced by the token. Default: Bearer ${token}.", False),
            ("auth_request_headers", "Sign-in headers (auth_request_headers)", "Used by login. A JSON "
             'array of {"name": "...", "value": "..."} objects sent with the sign-in request '
             "only; ${username}, ${password} and ${secret:<name>} are replaced.", False),
            ("request_timeout", "Timeout in seconds (request_timeout)", "Seconds to wait for the server, 1 to "
             "300. Default 30.", False),
            ("data_field", "Records field (data_field)", "The key, as a dotted path (for example data.items), "
             "that holds the records. Blank: the body itself is the array or the single "
             "record.", False),
            ("pagination_type", "Pagination type (pagination_type)", "none (default: one request), "
             "response_body, response_header, rfc5988, offset_limit or page_size. Each type uses "
             "only the settings below that name it; see the README.", False),
            ("response_attribute", "Next-page attribute (response_attribute)", "response_body: the "
             "dotted path in the body (for example meta.paging.next); response_header: the header "
             "name (for example X-Next-Page). A full https:// URL is followed (same host as "
             "collect_url only); anything else is sent as a parameter named after the last part. "
             "Required for those two types.", False),
            ("page_limit", "Page limit (page_limit)", "The most pages one run collects, 0 to 1000; 0 "
             "means every page up to 1000. Default 50. Used by every type except none.", False),
            ("last_page_expression", "Last page when (last_page_expression)", "response_body only: a "
             "condition on the response body, such as more == false or meta.next == null; when it "
             "is true the page is the last. Blank: the attribute alone decides.", False),
            ("next_relation", "Next link relation (next_relation)", "rfc5988 only: the Link header "
             "relation to follow. Default next.", False),
            ("current_relation", "Current link relation (current_relation)", "rfc5988 only, "
             "optional: the Link relation that names the page just fetched (for example self). A "
             "next link equal to it stops the run.", False),
            ("offset_field", "Offset parameter (offset_field)", "offset_limit only: the parameter "
             "that carries the offset. Default offset.", False),
            ("starting_offset", "Starting offset (starting_offset)", "offset_limit only: the first "
             "offset. Default 1, or 0 when zero_based_index is on.", False),
            ("limit_field", "Limit parameter (limit_field)", "offset_limit only: the parameter that "
             "carries the page size. Default limit.", False),
            ("record_limit", "Records per page (record_limit)", "offset_limit and page_size: the "
             "number of records asked for per page, 1 to 100000. Default 50. A shorter page is "
             "the last.", False),
            ("total_record_field", "Total records field (total_record_field)", "offset_limit and "
             "page_size: optional dotted path of the total record count in the body; paging stops "
             "when it is reached.", False),
            ("page_field", "Page parameter (page_field)", "page_size only: the parameter that "
             "carries the page number. Default page.", False),
            ("starting_page", "Starting page (starting_page)", "page_size only: the first page. "
             "Default 1, or 0 when zero_based_index is on.", False),
            ("size_field", "Size parameter (size_field)", "page_size only: the parameter that "
             "carries the page size. Default size.", False),
            ("total_page_field", "Total pages field (total_page_field)", "page_size only: optional "
             "dotted path of the total page count in the body; paging stops when it is reached.",
             False),
            ("zero_based_index", "Zero-based index (zero_based_index)", "offset_limit and page_size: "
             "true when the API counts from 0, which makes the default start 0. Default false.",
             False),
            ("stop_on_empty_results", "Stop on empty page (stop_on_empty_results)", "Every type except "
             "none: stop when a page holds no records. Default true.", False),
        ):
            scheme.add_argument(Argument(name, title=title, description=description,
                                         data_type=text, required_on_create=required,
                                         required_on_edit=False))
        return scheme

    def validate_input(self, definition):
        setup_logging()
        try:
            settings = core.parse_settings(definition.parameters)
            paging.parse_pagination(definition.parameters)
            auth_core.parse_auth(definition.parameters, settings)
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
        reader = []

        def read_secret(name):
            # Built on first use, so a collector that needs no secret never
            # calls splunkd.
            if not reader:
                reader.append(secrets.make_reader(inputs.metadata.get("server_uri"),
                                                  inputs.metadata.get("session_key")))
            return reader[0](name)

        for stanza, params in inputs.inputs.items():
            collect(stanza, params, checkpoint_dir, ew, read_secret=read_secret)


if __name__ == "__main__":
    sys.exit(RestCollector().run(sys.argv))
