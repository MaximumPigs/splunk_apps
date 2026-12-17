"""Integration tests for the splunklib wrapper around the gap-filling core.

These exercise the parts the pure-core tests cannot reach: option defaults, the
by-clause parsing splunklib hands over as bare words, and the cross-chunk
buffering that a command needing the whole result set depends on.

They require the vendored splunklib under apps/fillcontinuous/lib/, which the
module under test puts on sys.path itself.
"""

import csv
import io

import pytest

fillcontinuous = pytest.importorskip(
    "fillcontinuous",
    reason="vendored splunklib is missing; run scripts/vendor_splunklib.py",
)


@pytest.fixture
def command():
    """A command instance set up the way SearchCommand.process would."""
    instance = fillcontinuous.FillContinuousCommand()

    # process() calls options.reset() to apply declared defaults before parsing
    # arguments. These tests bypass process(), so they do it explicitly.
    instance.options.reset()

    # write_* go through the record writer, which only exists once process()
    # has run, so collect the messages instead.
    instance.messages = []

    # transform registers field names on the real writer. Use the SDK's own
    # RecordWriterV2 so first-record column semantics are the real ones, not a
    # copy of them.
    from splunklib.searchcommands.internals import RecordWriterV2
    instance._record_writer = RecordWriterV2(io.BytesIO())

    def _recorder(level):
        def writer(message, *args, **kwargs):
            # Must mirror splunklib's RecordWriter.write_message exactly, which
            # renders with str.format. An earlier version of this double used
            # %-formatting and happily "passed" a command whose real messages
            # came out as a literal "%d" in Splunk.
            instance.messages.append((level, message.format(*args, **kwargs)))
        return writer

    instance.write_info = _recorder("INFO")
    instance.write_warning = _recorder("WARN")
    instance.write_error = _recorder("ERROR")

    return instance


def test_module_declares_an_eventing_command(command):
    # An eventing command receives the whole result set at the search head,
    # which is what gap filling needs. A streaming type would see fragments.
    assert command.configuration.type == "events"


def test_option_defaults_are_applied(command):
    assert command.fillvalue == "0"
    # The ceilings are not declared as option defaults: prepare() fills them in
    # from the parsed text, so an unset option reads None until then.
    assert command.maxbuckets is None
    assert command.maxrows is None
    assert command.marker is None
    assert command.span is None
    command.fieldnames = ["host"]
    command.prepare()
    assert command._max_buckets == fillcontinuous.DEFAULT_MAX_BUCKETS
    assert command._max_rows == fillcontinuous.DEFAULT_MAX_ROWS


def _prepare_message(command):
    """prepare() must stop with exactly one ERROR; return its text."""
    with pytest.raises(SystemExit):
        command.prepare()
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1
    assert "Illegal value" not in errors[0]
    return errors[0]


@pytest.mark.parametrize("option,ceiling", [
    ("maxbuckets", "DEFAULT_MAX_BUCKETS"),
    ("maxrows", "DEFAULT_MAX_ROWS"),
])
def test_resource_ceilings_cannot_be_raised(command, option, ceiling):
    # A limit the search can switch off is not a limit. On a shared search head
    # one user raising these would exhaust memory for everyone.
    limit = getattr(fillcontinuous, ceiling)
    command.fieldnames = ["host"]

    for refused in (limit + 1, 10 ** 9):
        command.messages[:] = []
        setattr(command, option, str(refused))
        message = _prepare_message(command)
        assert option + "=" in message
        assert "from 1 to %d" % limit in message

    command.messages[:] = []
    setattr(command, option, str(limit))     # at the ceiling is fine
    command.prepare()
    assert getattr(command, "_max_" + option[3:]) == limit
    setattr(command, option, "10")           # lowering is fine
    command.prepare()
    assert getattr(command, "_max_" + option[3:]) == 10


@pytest.mark.parametrize("option,value,expected", [
    ("maxbuckets", "200000", "from 1 to 100000"),
    ("maxbuckets", "abc", "from 1 to 100000"),
    ("maxrows", "0", "from 1 to 1000000"),
    ("marker", "a b", "letters, digits"),
    ("by", "a b", "letters, digits"),
    ("start", "-24h@h", "epoch seconds"),
    ("end", "now", "epoch seconds"),
])
def test_a_refused_option_reaches_prepare_and_says_what_it_accepts(
        command, option, value, expected):
    # The SDK's own setter used to raise ValueError here, and splunklib turned
    # that into a bare "Illegal value" before prepare() ever ran.
    command.fieldnames = ["host"]
    command.options[option].value = value
    message = _prepare_message(command)
    assert option + "=" in message
    assert expected in message


def test_an_inverted_range_is_refused(command):
    command.fieldnames = ["host"]
    command.start = "1767227000"
    command.end = "1767200000"
    assert "later than" in _prepare_message(command)


def test_an_empty_range_is_refused(command):
    command.fieldnames = ["host"]
    command.start = command.end = "1767225600"
    assert "later than" in _prepare_message(command)


@pytest.mark.parametrize("option,value", [("marker", "{x}"), ("by", "host, {y}")])
def test_a_brace_in_an_option_does_not_crash_the_message(command, option, value):
    command.fieldnames = ["host"]
    command.options[option].value = value
    assert "{" in _prepare_message(command)


def test_the_first_wrong_option_is_the_one_reported(command):
    command.fieldnames = ["host"]
    command.marker = "a b"
    command.maxbuckets = "abc"
    command.start = "x"
    assert "marker=" in _prepare_message(command)


def test_a_lowered_maxbuckets_reaches_fill(command):
    command.fieldnames = ["host"]
    command.span = "60"
    command.maxbuckets = "10"
    command.prepare()
    command._finished = True
    list(command.transform(iter([
        {"_time": "0", "host": "a"}, {"_time": "6000", "host": "a"},
    ])))
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1 and "maxbuckets" in errors[0]


def test_options_the_sdk_took_are_still_taken(command):
    command.fieldnames = ["host"]
    command.maxbuckets = " 10 "
    command.maxrows = "+5"
    command.start = "1767225600.5"
    command.end = "1767312000"
    command.marker = "-x"
    command.by = "sourcetype, source"
    command.prepare()
    assert command._max_buckets == 10 and command._max_rows == 5
    assert command._start == 1767225600.5 and command._end == 1767312000.0
    assert command._group_fields == ["sourcetype", "source", "host"]


def test_by_keyword_and_commas_are_stripped_from_the_field_list(command):
    # splunklib delivers `by host, sourcetype` as bare words, keeping the
    # keyword and whatever commas survived tokenising.
    command.fieldnames = ["by", "host,", "sourcetype"]
    assert command._resolve_group_fields() == ["host", "sourcetype"]


def test_fields_may_arrive_as_one_comma_joined_token(command):
    command.fieldnames = ["host,sourcetype"]
    assert command._resolve_group_fields() == ["host", "sourcetype"]


def test_by_option_and_bare_fields_are_merged_without_duplicates(command):
    command.by = "host"
    command.fieldnames = ["host", "sourcetype"]
    assert command._resolve_group_fields() == ["host", "sourcetype"]


def test_grouping_by_time_is_dropped_with_a_warning(command):
    command.fieldnames = ["_time", "host"]
    assert command._resolve_group_fields() == ["host"]
    assert any(level == "WARN" for level, _ in command.messages)


def test_prepare_rejects_a_calendar_span(command):
    command.fieldnames = ["host"]
    command.span = "1mon"

    # error_exit writes the message and terminates the command.
    with pytest.raises(SystemExit):
        command.prepare()


def test_prepare_accepts_a_fixed_width_span(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()
    assert command._span_seconds == 3600.0


@pytest.mark.parametrize("option", ["start", "end"])
@pytest.mark.parametrize("text", ["inf", "-inf", "nan", "1e400"])
def test_prepare_rejects_a_non_finite_start_or_end(command, option, text):
    # validators.Float is plain float(), which accepts inf and nan and turns
    # "1e400" into inf without complaint, so prepare has to refuse them.
    command.fieldnames = ["host"]
    setattr(command, option, text)

    with pytest.raises(SystemExit):
        command.prepare()

    errors = [message for level, message in command.messages if level == "ERROR"]
    assert len(errors) == 1
    assert option + "=" in errors[0]
    assert "finite" in errors[0]


def test_prepare_accepts_a_finite_start_and_end(command):
    command.fieldnames = ["host"]
    command.start = "1767225600"
    command.end = "1767312000"

    command.prepare()

    assert not [m for level, m in command.messages if level == "ERROR"]


def test_transform_buffers_until_the_final_chunk(command):
    command.fieldnames = ["by", "host", "sourcetype"]
    command.span = "1h"
    command.prepare()

    first_chunk = [
        {"_time": "0", "host": "A", "sourcetype": "x", "count": "1"},
        {"_time": "0", "host": "B", "sourcetype": "y", "count": "2"},
    ]
    later_chunk = [
        {"_time": "7200", "host": "A", "sourcetype": "x", "count": "3"},
    ]

    # _execute_v2 sets _finished from each chunk's metadata before calling
    # transform. Anything emitted before the last chunk would be filled against
    # an incomplete picture of the data.
    command._finished = False
    assert list(command.transform(iter(first_chunk))) == []

    command._finished = True
    emitted = list(command.transform(iter(later_chunk)))

    # Three hourly buckets (0, 3600, 7200) across two series.
    assert len(emitted) == 6

    times = sorted({record["_time"] for record in emitted}, key=float)
    assert times == ["0", "3600", "7200"]

    gap = [r for r in emitted if r["_time"] == "3600" and r["host"] == "A"][0]
    assert gap == {"_time": "3600", "host": "A", "sourcetype": "x", "count": "0"}


def test_transform_treats_a_missing_finished_flag_as_final(command):
    # Under the v1 protocol _finished is never set. The command declares
    # chunked = true so that should not happen, but swallowing every row would
    # be a silent, baffling failure if it ever did.
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    rows = [{"_time": "0", "host": "A", "count": "1"}]
    assert len(list(command.transform(iter(rows)))) == 1


def test_transform_reports_a_bad_span_as_an_error_not_a_crash(command):
    command.fieldnames = ["host"]
    command.prepare()

    # A single bucket gives nothing to infer a span from.
    command._finished = True
    assert list(command.transform(iter([{"_time": "0", "host": "A"}]))) == []
    assert any(level == "ERROR" for level, _ in command.messages)


def test_summary_message_interpolates_its_counts(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    command._finished = True
    list(command.transform(iter([
        {"_time": "0", "host": "A", "count": "1"},
        {"_time": "7200", "host": "A", "count": "3"},
    ])))

    info = [text for level, text in command.messages if level == "INFO"]
    assert info, "expected a summary message"
    # Splunk renders these with str.format, so a %-style template would reach
    # the user with its placeholders intact and the numbers thrown away.
    assert "{}" not in info[0]
    assert "%d" not in info[0]
    assert "added 1 row(s) across 3 bucket(s) and 1 series." in info[0]


def test_skipped_row_warning_interpolates_its_count(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    command._finished = True
    list(command.transform(iter([
        {"_time": "0", "host": "A", "count": "1"},
        {"_time": "7200", "host": "A", "count": "3"},
        {"host": "A", "note": "no timestamp"},
    ])))

    warnings = [text for level, text in command.messages if level == "WARN"]
    assert any("passed through 1 row(s)" in text for text in warnings)


def test_a_brace_in_the_span_does_not_crash_the_message(command):
    # Error text is rendered through str.format too, so a brace in whatever the
    # user typed would raise instead of reporting the actual problem.
    command.fieldnames = ["host"]
    command.span = "1{h"

    with pytest.raises(SystemExit):
        command.prepare()

    errors = [text for level, text in command.messages if level == "ERROR"]
    assert any("1{h" in text for text in errors)


def test_transform_clears_its_buffer_between_runs(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    command._finished = True
    list(command.transform(iter([{"_time": "0", "host": "A", "count": "1"}])))
    assert command._buffered == []


def _written_rows(command, records):
    """Drive transform the way the SDK does and parse what reaches the wire."""
    command._finished = True
    command._record_writer.write_records(command.transform(iter(records)))
    text = command._record_writer._buffer.getvalue()
    # The first CSV block is the header plus rows; __mv_ columns are SDK noise.
    rows = list(csv.DictReader(io.StringIO(text)))
    return [{k: v for k, v in row.items() if not k.startswith("__mv_")} for row in rows]


def test_real_rows_keep_internal_fields_when_a_filled_row_comes_first(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    # host b at 0 and host a at 7200: the first row out is a synthesised
    # (0, a). Without registering the union on custom_fields this test fails,
    # because the chunk's columns come from that synthesised row.
    rows = _written_rows(command, [
        {"_time": "0", "host": "b", "_raw": "event 1", "_extra": "x1"},
        {"_time": "7200", "host": "a", "_raw": "event 2", "_extra": "x2"},
    ])

    assert rows[0]["host"] == "a" and rows[0]["_time"] == "0"      # synthesised first
    real = {(r["_time"], r["host"]): r for r in rows if r["_raw"]}
    assert real[("0", "b")]["_raw"] == "event 1"
    assert real[("0", "b")]["_extra"] == "x1"
    assert real[("7200", "a")]["_raw"] == "event 2"
    assert real[("7200", "a")]["_extra"] == "x2"
    synthesised = [r for r in rows if (r["_time"], r["host"]) not in real]
    assert len(synthesised) == 4
    assert all(r["_raw"] == "" and r["_extra"] == "" for r in synthesised)


def test_a_multivalue_group_value_reaches_the_wire_as_multivalue(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    command._finished = True
    command._record_writer.write_records(command.transform(iter([
        {"_time": "0", "host": ["a", "b"], "count": "1"},
        {"_time": "7200", "host": "a", "count": "2"},
    ])))
    text = command._record_writer._buffer.getvalue()
    rows = list(csv.DictReader(io.StringIO(text)))

    assert len(rows) == 6
    multi = [r for r in rows if r["host"] == "a\nb"]
    assert len(multi) == 3
    # Filled rows carry the multivalue marker too, not a repr or a joined string.
    assert all(r["__mv_host"] == "$a$;$b$" for r in multi)


def test_a_passthrough_row_keeps_a_field_no_timed_row_has(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    rows = _written_rows(command, [
        {"_time": "0", "host": "a", "count": "1"},
        {"_time": "7200", "host": "a", "count": "2"},
        {"host": "a", "count": "3", "only_here": "y"},
    ])

    assert [r["only_here"] for r in rows if r["only_here"]] == ["y"]


# ---------------------------------------------------------------------------
# marker= must name a new field (item 248)
# ---------------------------------------------------------------------------

def _prepare_error(command):
    with pytest.raises(SystemExit):
        command.prepare()
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1
    return errors[0]


def test_prepare_refuses_a_marker_naming_a_group_by_field(command):
    command.fieldnames = ["host"]
    command.marker = "host"
    error = _prepare_error(command)
    assert "marker=host" in error
    assert "group-by" in error


def test_prepare_refuses_a_marker_naming_a_by_option_field(command):
    command.by = "host"
    command.marker = "host"
    assert "marker=host" in _prepare_error(command)


def test_prepare_refuses_a_marker_in_a_by_list_with_commas(command):
    command.fieldnames = ["by", "host,", "sourcetype"]
    command.marker = "sourcetype"
    assert "marker=sourcetype" in _prepare_error(command)


@pytest.mark.parametrize("name", ["_time", "_span", "__mv_host"])
def test_prepare_refuses_a_reserved_marker(command, name):
    command.fieldnames = ["host"]
    command.marker = name
    assert "marker=" + name in _prepare_error(command)


def test_prepare_accepts_a_new_marker_name(command):
    command.fieldnames = ["host"]
    command.marker = "was_filled"
    command.prepare()


def test_transform_refuses_a_marker_naming_an_existing_field(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.marker = "count"
    command.prepare()

    command._finished = True
    rows = list(command.transform(iter([
        {"_time": "0", "host": "a", "count": "1"},
        {"_time": "7200", "host": "b", "count": "2"},
    ])))

    assert rows == []
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1 and "marker=count" in errors[0]


# ---------------------------------------------------------------------------
# The search's timezone (item 250)
# ---------------------------------------------------------------------------

def _tz_fixture(name):
    import json
    import os
    path = os.path.join(os.path.dirname(__file__), "data", "fillcontinuous_tz.json")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)[name]


def _with_info_csv(command, tmp_path, tz, token="SECRET-SESSION-TOKEN"):
    """Point the command at a dispatch directory whose info.csv carries ``tz``."""
    import types
    if tz is not None:
        with open(str(tmp_path / "info.csv"), "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["_sid", "_auth_token", "_tz", "_search_et"])
            writer.writerow(["1", token, tz, "0"])
    command._protocol_version = 2
    command._metadata = types.SimpleNamespace(
        searchinfo=types.SimpleNamespace(dispatch_dir=str(tmp_path)))
    command._search_results_info = None


LONDON_OCT = {23: 1792710000, 24: 1792796400, 25: 1792882800, 26: 1792972800,
              27: 1793059200, 28: 1793145600}


def _run_end_extension(command):
    command.span = "1d"
    command.end = float(LONDON_OCT[28])
    command._group_fields = ["host"]
    command._span_seconds = 86400.0
    command._finished = True
    rows = [{"_time": str(LONDON_OCT[d]), "host": "a", "count": "1"} for d in (23, 24)]
    return [int(float(r["_time"])) for r in command.transform(iter(rows))]


def test_the_searchs_timezone_places_end_rows_on_local_midnight(command, tmp_path):
    _with_info_csv(command, tmp_path, _tz_fixture("london"))
    assert _run_end_extension(command) == [LONDON_OCT[d] for d in range(23, 28)]


@pytest.mark.parametrize("tz", [None, "", "garbage", "### SERIALIZED TIMEZONE FORMAT 9.0;$",
                                "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@5 3;$"])
def test_without_a_usable_timezone_rows_are_placed_as_before(command, tmp_path, tz, caplog):
    _with_info_csv(command, tmp_path, tz)
    # Fixed 86400 s steps from the last real row: the buckets drift to 23:00.
    assert _run_end_extension(command) == [
        LONDON_OCT[23], LONDON_OCT[24], 1792882800, 1792969200, 1793055600, 1793142000]
    # Nothing for the person searching: no warning or error message in the results.
    assert [m for m in command.messages if m[0] in ("WARN", "ERROR")] == []


def test_a_missing_dispatch_directory_is_not_an_error(command):
    command._protocol_version = 2
    command._metadata = None
    assert _run_end_extension(command)[-1] == 1793142000
    assert [m for m in command.messages if m[0] in ("WARN", "ERROR")] == []


def test_the_log_line_holds_neither_the_timezone_text_nor_the_session_token(command, tmp_path, caplog):
    import logging
    _with_info_csv(command, tmp_path, "### SERIALIZED TIMEZONE FORMAT 1.0;oops")
    with caplog.at_level(logging.DEBUG):
        command.logger.addHandler(caplog.handler)
        try:
            _run_end_extension(command)
        finally:
            command.logger.removeHandler(caplog.handler)
    text = caplog.text
    assert "could not read the search's timezone" in text
    assert "SECRET-SESSION-TOKEN" not in text
    assert "oops" not in text
    assert str(tmp_path) not in text


def test_a_sub_day_span_does_not_read_the_timezone(command, tmp_path):
    # A usable zone in info.csv, so only the span check can make the answer None.
    _with_info_csv(command, tmp_path, _tz_fixture("london"))
    command._span_seconds = 86400.0
    assert command._search_timezone() is not None
    command._search_results_info = None
    command._span_seconds = 3600.0
    assert command._search_timezone() is None
