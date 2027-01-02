"""Integration tests for the splunklib wrapper around the gap-filling core.

These exercise the parts the pure-core tests cannot reach: option defaults, the
by-clause parsing splunklib hands over as bare words, and the cross-chunk
buffering that a command needing the whole result set depends on.

They require the vendored splunklib under apps/fillcontinuous/lib/, which the
module under test puts on sys.path itself.
"""

import csv
import io
import re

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


def test_the_readme_quotes_the_time_warning_word_for_word(command):
    # The README quotes the warning so a person can search for the text the
    # search shows them. It must be on one line, or a search of the file for
    # the whole message finds nothing.
    import os

    command.fieldnames = ["_time", "host"]
    command._resolve_group_fields()
    warnings = [text for level, text in command.messages if level == "WARN"]
    assert len(warnings) == 1, command.messages
    readme = os.path.join(
        os.path.dirname(fillcontinuous.__file__), os.pardir, "README.md")
    with open(readme, encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    assert any("`%s`" % warnings[0] in line for line in lines), warnings[0]


def test_prepare_accepts_a_calendar_span(command):
    command.fieldnames = ["host"]
    command.span = "1mon"
    command.prepare()
    assert command._parsed_span.text == "1mon"
    # The option still holds what was typed: splunklib keeps it in `_span`.
    assert command.span == "1mon"
    assert command.messages == []


def test_a_run_without_a_span_needs_nothing_set_by_prepare(command):
    assert command._parsed_span is None


def test_prepare_refuses_a_calendar_span_bin_does_not_make(command):
    command.fieldnames = ["host"]
    command.span = "13mon"

    # error_exit writes the message and terminates the command.
    with pytest.raises(SystemExit):
        command.prepare()
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1, command.messages
    assert errors[0].endswith("for example span=1mon."), errors


@pytest.mark.parametrize("typed", [
    "1w@w1+6h", "1w@foo", "1w@w9", "1w@", "1w@W1", "1w@week1", "1w@mon", "1w@d",
    "1d@d+6h", "1d@foo", "1d@", "1mon@w8",
])
def test_prepare_refuses_a_snap_before_any_row_is_read(command, typed):
    command.fieldnames = ["host"]
    command.span = typed

    with pytest.raises(SystemExit):
        command.prepare()
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1, command.messages
    assert errors[0].startswith("Could not read span"), errors
    assert errors[0].endswith("give the span without the @ part."), errors


def test_prepare_accepts_a_fixed_width_span(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()
    assert command._parsed_span == 3600.0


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
    command.start = "0"
    command.prepare()

    # A single bucket gives nothing to infer a span from, and start= needs one.
    command._finished = True
    assert list(command.transform(iter([{"_time": "0", "host": "A"}]))) == []
    assert any(level == "ERROR" for level, _ in command.messages)


@pytest.mark.parametrize("span,rows,expected", [
    (None, [{"_time": "0", "host": "A", "count": "1"}], "one bucket"),
    ("1h", [{"_time": "0", "host": "A", "count": "1"}],
     ["fillcontinuous added 0 row(s) across 1 bucket(s) and 1 series."]),
    (None, [{"host": "A", "count": "1"}], []),
])
def test_one_bucket_without_a_span_returns_the_rows_and_says_why_once(command, span, rows,
                                                                      expected):
    command.fieldnames = ["host"]
    command.span = span
    command.prepare()

    command._finished = True
    assert list(command.transform(iter([dict(row) for row in rows]))) == rows
    infos = [text for level, text in command.messages if level == "INFO"]
    if expected == "one bucket":
        expected = [fillcontinuous.one_bucket_note()]
    assert infos == expected
    assert [m for m in command.messages if m[0] == "ERROR"] == []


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


_NONE_FILLED = "fillcontinuous added no rows: it passed through %d row(s) with no numeric _time"
_SOME_FILLED = "fillcontinuous passed through %d row(s) with no numeric _time"
_TEXT = (". It is text or not a finite number there: format _time only after this command, "
         "or turn text back into a time with strptime first.")
_TEXT_SOME = (". It is text or not a finite number there: format _time and add totals only "
              "after this command, or turn text back into a time with strptime first.")
_MISSING_ALL = (". Each row needs one _time: keep _time in the stats by list "
                "(stats count by _time, host), rename or remove it only after this command, "
                "and check any strptime format.")
_MISSING_SOME = (". Each row needs one _time value to be filled around: keep _time in every "
                 "stats by list, add totals or change _time only after this command, and "
                 "check any strptime format.")
_BOTH = (": %d without one value, %d not a number. Keep _time in every stats by list, "
         "format it and add totals only after this command, or use strptime on text.")


def _run_over(command, records, span="1h"):
    """The rows and the messages of one run over ``records``, grouped by host."""
    command.fieldnames = ["host"]
    command.span = span
    command.prepare()
    command._finished = True
    return list(command.transform(iter([dict(row) for row in records]))), command.messages


def _warned(messages):
    return [text for level, text in messages if level == "WARN"]


@pytest.mark.parametrize("fields,advice", [
    # Left out of the stats by list, or renamed or removed before the command.
    ({}, _MISSING_ALL),
    ({"day": "2026-01-01 00:00"}, _MISSING_ALL),
    ({"_time": ""}, _MISSING_ALL),
    # strptime with a format that does not match the text
    ({"day": "2026-01-01 00:00", "_time": ""}, _MISSING_ALL),
    # stats values(_time) as _time
    ({"_time": ["0", "7200"]}, _MISSING_ALL),
    # strftime, convert ctime
    ({"_time": "2026-01-01 00:00"}, _TEXT),
    ({"_time": "inf"}, _TEXT),
    # strftime with underscores, which float() alone would read as a number
    ({"_time": "2026_01_02"}, _TEXT),
])
def test_rows_that_all_lack_a_usable_time_say_nothing_was_added_and_what_to_do(command, fields,
                                                                               advice):
    records = [dict(fields, host=host, count=count) for host, count in (("A", "1"), ("B", "2"))]

    rows, messages = _run_over(command, records)

    assert rows == records
    assert messages == [("WARN", _NONE_FILLED % 2 + advice)]


@pytest.mark.parametrize("fields,advice", [
    ({}, _MISSING_SOME),             # a totals row: addcoltotals, appendpipe
    ({"_time": ""}, _MISSING_SOME),
    ({"_time": "garbage"}, _TEXT_SOME),
    ({"_time": "2026_01_02"}, _TEXT_SOME),
    # addcoltotals labelfield=_time label=Total
    ({"_time": "Total"}, _TEXT_SOME),
])
def test_rows_without_a_time_beside_good_rows_are_counted_and_the_rest_filled(command, fields,
                                                                              advice):
    good = [{"_time": "0", "host": "A", "count": "1"}, {"_time": "7200", "host": "A", "count": "3"}]
    bad = dict(fields, count="4")

    rows, messages = _run_over(command, good + [bad])

    assert len(rows) == 4 and rows[-1] == bad
    assert messages == [
        ("WARN", _SOME_FILLED % 1 + advice),
        ("INFO", "fillcontinuous added 1 row(s) across 3 bucket(s) and 1 series."),
    ]


@pytest.mark.parametrize("good,head", [(0, _NONE_FILLED), (1, _SOME_FILLED)])
def test_rows_with_no_time_and_rows_with_text_get_one_warning_with_both_counts(command, good,
                                                                               head):
    records = [{"_time": "0", "host": "A"}] * good + [
        {"host": "A"},
        {"_time": "2026-01-01 00:00", "host": "A"},
        {"_time": "2026-01-01 01:00", "host": "A"},
    ]

    _, messages = _run_over(command, records)

    assert _warned(messages) == [head % 3 + _BOTH % (1, 2)]


def test_rows_that_all_have_a_time_get_no_warning(command):
    _, messages = _run_over(command, [{"_time": "0", "host": "A"}, {"_time": "7200", "host": "A"}])

    assert _warned(messages) == []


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


def test_rows_added_between_events_leave_splunks_fields_empty_on_the_wire(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    # host b at 0 and host a at 7200, so the first row out is a synthesised one
    # and decides the order of the columns.
    command._finished = True
    command._record_writer.write_records(command.transform(iter([
        {"_time": "0", "host": "b", "index": "main", "source": "s1", "bytes": "5",
         "_raw": "event 1"},
        {"_time": "7200", "host": "a", "index": "main", "source": "s2", "bytes": "7",
         "_raw": "event 2"},
    ])))
    text = command._record_writer._buffer.getvalue()
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)

    added = [(r["index"], r["source"], r["bytes"]) for r in rows if not r["_raw"]]
    assert added == [("", "", "0")] * 4
    # Unquoted: "" would reach Splunk as an empty string, which stats by keeps.
    assert '""' not in text
    assert sorted((r["index"], r["source"]) for r in rows if r["_raw"]) == [
        ("main", "s1"), ("main", "s2")]
    # The columns stand as before, though the first row has nothing in two of them.
    assert [name for name in reader.fieldnames if not name.startswith("__mv_")] == [
        "_time", "host", "index", "source", "bytes", "_raw"]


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


def _with_info_csv(command, tmp_path, tz, token="SECRET-SESSION-TOKEN",
                   search_et="0", search_lt=None):
    """Point the command at a dispatch directory whose info.csv carries ``tz``.

    ``search_et`` and ``search_lt`` are the search's window as the file holds
    it; None leaves the column out, which is what an All time search writes.
    """
    import types
    if tz is not None:
        columns = [("_sid", "1"), ("_auth_token", token), ("_tz", tz)]
        columns += [(name, value) for name, value in
                    (("_search_et", search_et), ("_search_lt", search_lt))
                    if value is not None]
        with open(str(tmp_path / "info.csv"), "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow([name for name, _ in columns])
            writer.writerow([value for _, value in columns])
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
    command._parsed_span = 86400.0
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
    command._parsed_span = 86400.0
    assert command._search_timezone() is not None
    command._search_results_info = None
    command._parsed_span = 3600.0
    assert command._search_timezone() is None


# ---------------------------------------------------------------------------
# Calendar spans (#435)
# ---------------------------------------------------------------------------

# Local midnights on the 1st, January to April 2026.
MONTHS_2026 = {"london": [1767225600, 1769904000, 1772323200, 1774998000],
               "kolkata": [1767205800, 1769884200, 1772303400, 1774981800]}


def _monthly(command, moments, span="1mon"):
    command.fieldnames = ["host"]
    command.span = span
    command.prepare()
    command._finished = True
    rows = [{"_time": str(moment), "host": "a", "avg": "100"} for moment in moments]
    return [(int(float(row["_time"])), row["avg"]) for row in command.transform(iter(rows))]


def _messages(command, level):
    return [text for name, text in command.messages if name == level]


@pytest.mark.parametrize("zone", ["london", "kolkata"])
def test_months_are_filled_in_the_searchs_timezone(command, tmp_path, zone):
    _with_info_csv(command, tmp_path, _tz_fixture(zone))
    jan, feb, mar, apr = MONTHS_2026[zone]
    assert _monthly(command, [jan, apr]) == [
        (jan, "100"), (feb, "0"), (mar, "0"), (apr, "100")]
    assert _messages(command, "WARN") == [] and _messages(command, "ERROR") == []


@pytest.mark.parametrize("tz", [None, "", "### SERIALIZED TIMEZONE FORMAT 1.0;oops"])
def test_a_calendar_span_without_a_usable_timezone_is_one_error_and_no_rows(
        command, tmp_path, tz, caplog):
    import logging
    _with_info_csv(command, tmp_path, tz)
    command.logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.DEBUG):
            assert _monthly(command, [1767225600, 1774998000]) == []
    finally:
        command.logger.removeHandler(caplog.handler)
    errors = _messages(command, "ERROR")
    assert len(errors) == 1 and "needs the search's time zone" in errors[0], command.messages
    assert "could not read the search's timezone; span=1mon is refused" in caplog.text
    assert "SECRET-SESSION-TOKEN" not in caplog.text and "oops" not in caplog.text


def test_rows_that_begin_no_bucket_are_warned_about(command, tmp_path):
    _with_info_csv(command, tmp_path, _tz_fixture("london"))
    jan = MONTHS_2026["london"][0]
    assert [moment for moment, _ in _monthly(command, [jan, jan + 86400])] == [jan, jan + 86400]
    warnings = _messages(command, "WARN")
    assert len(warnings) == 1, command.messages
    assert "does not begin a 1mon bucket in this search's time zone," in warnings[0]


# 1 January, 1 February and 1 April 2026, 00:00 UTC: monthly rows, March missing.
_MONTHLY_ROWS = (1767225600, 1769904000, 1775001600)
# What span=31d gives them: its one filled row is on 4 March.
_FILLED_AT_31D = [(1767225600, "100"), (1769904000, "100"), (1772582400, "0"),
                  (1775001600, "100")]
_OFF_AT_31D = ("fillcontinuous: real rows at _time 1769904000 and 1775001600 are not a whole "
               "number of span=31d%s apart (1 such gap), so filled rows miss them. ")


def test_monthly_rows_with_no_span_are_warned_to_give_span_1mon(command):
    assert _monthly(command, _MONTHLY_ROWS, span=None) == _FILLED_AT_31D
    assert _messages(command, "WARN") == [
        _OFF_AT_31D % " (inferred)"
        + "For monthly rows give span=1mon, else run bin _time span=31d before stats."]
    assert _messages(command, "ERROR") == []


def test_the_same_rows_with_span_31d_typed_keep_the_general_advice(command):
    assert _monthly(command, _MONTHLY_ROWS, span="31d") == _FILLED_AT_31D
    assert _messages(command, "WARN") == [
        _OFF_AT_31D % "" + "Run bin _time span=31d before stats, or match the span to the bin."]


# ---------------------------------------------------------------------------
# start=earliest and end=latest (item 270)
# ---------------------------------------------------------------------------

T0 = 1767225600


def _windowed(command, tmp_path, start, end, search_et, search_lt, span="1h"):
    command.fieldnames = ["host"]
    command.span = span
    command.start = start
    command.end = end
    _with_info_csv(command, tmp_path, "", search_et=search_et, search_lt=search_lt)
    command.prepare()
    # The search's window is read on the last chunk, from the file as it is
    # then: splunkd writes _search_et / _search_lt after getinfo.


def _window(command):
    return command._resolve_window()


def _final_message(command):
    """Run the last chunk; it must stop with exactly one ERROR, whose text is returned."""
    command.prepare()
    command._finished = True
    assert list(command.transform(iter([{"_time": str(T0), "host": "a"}]))) == []
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1
    return errors[0]


def _epochs(command, times):
    command._finished = True
    rows = [{"_time": str(t), "host": "a", "count": "1"} for t in times]
    return [int(float(r["_time"])) for r in command.transform(iter(rows))]


def test_start_earliest_and_end_latest_cover_the_searchs_window(command, tmp_path):
    _windowed(command, tmp_path, "earliest", "latest",
              "1767225600.000000000", "1767312000.000000000")
    assert _window(command) == (float(T0), float(T0 + 86400))
    assert _epochs(command, [T0 + 7200]) == [T0 + 3600 * i for i in range(24)]
    assert [m for m in command.messages if m[0] != "INFO"] == []


def test_an_all_time_search_of_one_bucket_asks_for_epoch_seconds(command, tmp_path):
    # earliest and latest were just tried and gave nothing, so the advice must
    # not send the person back to them.
    _windowed(command, tmp_path, "earliest", "latest", None, None, span=None)
    assert _epochs(command, [T0]) == [T0]
    assert command.messages == [
        ("INFO", fillcontinuous.all_time_note("start")),
        ("INFO", fillcontinuous.all_time_note("end")),
        ("INFO", fillcontinuous.one_bucket_note(True)),
    ]


def test_one_bucket_with_the_searchs_earliest_in_force_is_still_refused(command, tmp_path):
    _windowed(command, tmp_path, "earliest", "latest", "1767225600.000000000", None, span=None)
    command._finished = True
    assert list(command.transform(iter([{"_time": str(T0), "host": "a"}]))) == []
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1 and errors[0].startswith(
        "Cannot infer a span from a single time bucket"), errors


def test_an_unaligned_window_includes_the_bucket_that_holds_start(command, tmp_path):
    _windowed(command, tmp_path, " Earliest ", "LATEST",
              "1767225600.500000000", "1767232800.000000000")
    assert _window(command)[0] == T0 + 0.5
    assert _epochs(command, [T0 + 3600]) == [T0, T0 + 3600]


def test_a_keyword_mixes_with_an_epoch(command, tmp_path):
    _windowed(command, tmp_path, "earliest", str(T0 + 7200),
              "1767225600.000000000", "1767312000.000000000")
    assert _window(command) == (float(T0), float(T0 + 7200))
    command.messages[:] = []
    _windowed(command, tmp_path, str(T0 + 7200), "latest",
              "1767225600.000000000", "1767312000.000000000")
    assert _window(command) == (float(T0 + 7200), float(T0 + 86400))


def test_an_all_time_search_fills_only_the_datas_own_range_and_says_so(command, tmp_path):
    _windowed(command, tmp_path, "earliest", "latest", None, None)
    assert _window(command) == (None, None)
    assert _epochs(command, [T0, T0 + 10800]) == [T0 + 3600 * i for i in range(4)]
    infos = [text for level, text in command.messages if level == "INFO"]
    assert infos[:2] == [fillcontinuous.all_time_note("start"),
                         fillcontinuous.all_time_note("end")]


def test_the_all_time_note_is_written_even_when_nothing_was_filled(command, tmp_path):
    _windowed(command, tmp_path, "earliest", "latest", None, None)
    assert _epochs(command, [T0, T0 + 3600]) == [T0, T0 + 3600]
    infos = [text for level, text in command.messages if level == "INFO"]
    assert infos[:2] == [fillcontinuous.all_time_note("start"),
                         fillcontinuous.all_time_note("end")]


def test_only_the_missing_end_falls_back(command, tmp_path):
    _windowed(command, tmp_path, "earliest", "latest", "1767225600.000000000", None)
    assert _window(command) == (float(T0), None)
    assert _epochs(command, [T0 + 7200]) == [T0, T0 + 3600, T0 + 7200]
    infos = [text for level, text in command.messages if level == "INFO"]
    assert infos[0] == fillcontinuous.all_time_note("end") and len(infos) == 2


def test_a_zero_earliest_and_infinite_latest_are_all_time(command, tmp_path):
    _windowed(command, tmp_path, "earliest", "latest", "0.000000000", "+Infinity")
    assert _window(command) == (None, None)


# What info.csv holds for the latest time of `| tstats ... where earliest=-10m`.
NO_LATEST = "2147483647.000000000"


def test_a_latest_time_of_2147483647_ends_at_the_data_and_says_so(command, tmp_path):
    _windowed(command, tmp_path, "earliest", "latest", "1767225600.000000000", NO_LATEST)
    assert _epochs(command, [T0, T0 + 7200]) == [T0, T0 + 3600, T0 + 7200]
    assert _infos(command)[0] == fillcontinuous.all_time_note("end")
    assert len(_infos(command)) == 2
    assert [m for m in command.messages if m[0] != "INFO"] == []


def test_one_bucket_with_a_latest_time_of_2147483647_keeps_its_row(command, tmp_path):
    # Only end=latest, so nothing else is in force: this stopped with an error.
    _windowed(command, tmp_path, None, "latest", "1767225600.000000000", NO_LATEST, span=None)
    command._finished = True
    row = {"_time": str(T0), "host": "a", "count": "1"}
    assert list(command.transform(iter([dict(row)]))) == [row]
    assert command.messages == [
        ("INFO", fillcontinuous.all_time_note("end")),
        ("INFO", fillcontinuous.one_bucket_note(True)),
    ]


def test_an_end_typed_as_2147483647_still_fills_to_that_date(command, tmp_path):
    _windowed(command, tmp_path, None, "2147483647", None, NO_LATEST, span="365d")
    filled = _epochs(command, [T0])
    assert filled[0] == T0
    assert 2147483647 - 365 * 86400 <= filled[-1] < 2147483647
    assert not [text for text in _infos(command) if "end=latest" in text]


def test_a_window_that_ends_before_a_literal_start_is_refused(command, tmp_path):
    command.fieldnames = ["host"]
    command.start = str(T0 + 86400)
    command.end = "latest"
    _with_info_csv(command, tmp_path, "", search_et=str(T0), search_lt=str(T0 + 3600))
    message = _final_message(command)
    assert "end=latest, the search's latest time (%d)" % (T0 + 3600) in message
    assert "later than start=%d" % (T0 + 86400) in message and "swap" not in message


def test_a_literal_end_before_the_searchs_earliest_names_start_earliest(command, tmp_path):
    command.fieldnames = ["host"]
    command.start = "earliest"
    command.end = str(T0)
    _with_info_csv(command, tmp_path, "", search_et=str(T0 + 7200), search_lt=str(T0 + 86400))
    message = _final_message(command)
    assert "end=%d is not later than start=earliest" % T0 in message
    assert "(%d)" % (T0 + 7200) in message and "swap" not in message


def test_a_wide_window_meets_the_bucket_limit(command, tmp_path):
    _windowed(command, tmp_path, "earliest", "latest",
              str(T0), str(T0 + 7 * 86400), span="1s")
    command._finished = True
    list(command.transform(iter([{"_time": str(T0), "host": "a"}])))
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1 and "100000" in errors[0]


_NO_INFO = "fillcontinuous start=earliest needs the search's time range, but the " \
    "search's info file could not be read. Give epoch seconds instead, for " \
    "example start=1767225600."


def test_a_missing_info_file_stops_the_search_with_the_fix(command, tmp_path):
    command.fieldnames = ["host"]
    command.start = "earliest"
    _with_info_csv(command, tmp_path, None)       # a directory with no info.csv
    assert _final_message(command) == _NO_INFO


def test_an_empty_info_file_stops_the_search_with_the_fix(command, tmp_path):
    command.fieldnames = ["host"]
    command.start = "earliest"
    _with_info_csv(command, tmp_path, None)
    (tmp_path / "info.csv").write_text("")
    assert _final_message(command) == _NO_INFO


def test_an_unreadable_info_file_stops_the_search_with_the_fix(command):
    command.fieldnames = ["host"]
    command.start = "earliest"
    command._metadata = None            # no dispatch directory to read from
    message = _final_message(command)
    assert message == _NO_INFO


@pytest.mark.parametrize("option,column,field,keyword,bad", [
    (option, column, field, keyword, bad)
    for option, column, field, keyword, extra in (
        ("start", "search_et", "_search_et", "earliest", "+Infinity"),
        ("end", "search_lt", "_search_lt", "latest", "-Infinity"))
    for bad in ["abc", "nan", "x" * 500, extra]
])
def test_a_malformed_window_value_names_the_field(command, tmp_path, option, column,
                                                  field, keyword, bad):
    command.fieldnames = ["host"]
    setattr(command, option, keyword)
    good = {"search_et": str(T0), "search_lt": str(T0 + 3600)}
    good[column] = bad
    _with_info_csv(command, tmp_path, "", search_et=good["search_et"],
                   search_lt=good["search_lt"])
    message = _final_message(command)
    assert "%s=%s" % (option, keyword) in message and field in message
    assert "epoch seconds" in message and len(message) < 256
    assert "x" * 100 not in message


def test_the_auth_token_reaches_no_message_and_no_log(command, tmp_path, caplog):
    import logging
    command.fieldnames = ["host"]
    command.start = "earliest"
    _with_info_csv(command, tmp_path, "", search_et="abc")
    with caplog.at_level(logging.DEBUG):
        command.logger.addHandler(caplog.handler)
        try:
            message = _final_message(command)
        finally:
            command.logger.removeHandler(caplog.handler)
    assert "SECRET-SESSION-TOKEN" not in message + caplog.text
    assert str(tmp_path) not in message + caplog.text


def test_a_failed_read_is_logged_without_the_path(command, tmp_path, caplog):
    import logging
    command.fieldnames = ["host"]
    command.start = "earliest"
    _with_info_csv(command, tmp_path, None)
    with caplog.at_level(logging.DEBUG):
        command.logger.addHandler(caplog.handler)
        try:
            _final_message(command)
        finally:
            command.logger.removeHandler(caplog.handler)
    # The SDK logs the path itself, in search.log; this command's own lines
    # must not repeat it.
    ours = [r.getMessage() for r in caplog.records if r.filename == "fillcontinuous.py"]
    assert any("info file" in line for line in ours)
    assert str(tmp_path) not in " ".join(ours)


@pytest.mark.parametrize("option,value", [
    ("start", "latest"), ("end", "earliest"), ("start", "-24h@h"), ("end", "now"),
])
def test_other_words_are_still_refused_and_the_message_names_the_keyword(
        command, tmp_path, option, value):
    command.fieldnames = ["host"]
    setattr(command, option, value)
    _with_info_csv(command, tmp_path, "", search_et=str(T0), search_lt=str(T0 + 3600))
    message = _prepare_message(command)
    keyword = "earliest" if option == "start" else "latest"
    assert "%s=%s for the search's own time" % (option, keyword) in message
    assert len(message) < 256


def test_the_window_is_read_as_the_file_is_on_the_last_chunk_not_at_getinfo(command, tmp_path):
    """splunkd writes _search_et / _search_lt after getinfo (seen live: a search
    with a picker window read as All time when the file was read in prepare())."""
    command.fieldnames = ["host"]
    command.span = "1h"
    command.start, command.end = "earliest", "latest"
    _with_info_csv(command, tmp_path, "", search_et=None, search_lt=None)   # getinfo
    command.prepare()
    _with_info_csv(command, tmp_path, "", search_et=str(T0), search_lt=str(T0 + 7200))
    assert _epochs(command, [T0 + 3600]) == [T0, T0 + 3600]
    notes = [text for level, text in command.messages if level == "INFO"]
    assert fillcontinuous.all_time_note("start") not in notes, notes
    assert fillcontinuous.all_time_note("end") not in notes, notes


# ---------------------------------------------------------------------------
# An option the command does not take (item 273)
# ---------------------------------------------------------------------------

OWN_OPTIONS = "span, fillvalue, marker, start, end, maxbuckets, maxrows, by"


def _parse(command, *arguments):
    """Feed arguments through the SDK's own option loop, as getinfo does.

    The loop is the SDK's (process_protocol_v2); only its first three lines are
    repeated here, so what is under test is the command's parser override.
    """
    for argument in arguments:
        result = command._protocol_v2_option_parser(argument)
        if len(result) == 1:
            command.fieldnames.append(str(result[0]))
        else:
            name, value = result
            try:
                command.options[str(name)].value = value
            except KeyError:
                raise AssertionError("an unknown option reached the SDK: " + argument)
            except ValueError:
                raise AssertionError("an illegal value reached the SDK: " + argument)


def _refused(command, *arguments):
    command.fieldnames = []
    command._refused_options = []
    command.messages[:] = []
    _parse(command, *arguments)
    with pytest.raises(SystemExit):
        command.prepare()
    errors = [text for level, text in command.messages if level == "ERROR"]
    assert len(errors) == 1, errors
    return errors[0]


def test_a_misspelled_option_is_reported_with_a_suggestion_and_the_options(command):
    message = _refused(command, "span=1h", "maxbucket=10", "by", "host")
    assert "Unrecognized option: maxbucket=10 (did you mean maxbuckets?)" in message
    assert message.endswith(OWN_OPTIONS + ".")


def test_a_brace_in_an_unknown_option_name_or_value_is_reported_as_typed(command):
    assert "max{x}=10" in _refused(command, "max{x}=10", "by", "host")
    assert "bogus=}{" in _refused(command, "span=1h", "bogus=}{", "by", "host")
    assert "bogus={0}" in _refused(command, "bogus={0}", "by", "host")


def test_several_unknown_options_are_reported_together(command):
    message = _refused(command, "maxbucket=10", "maxrow=5", "by", "host")
    assert "Unrecognized options: maxbucket=10 (did you mean maxbuckets?), maxrow=5" in message


def test_an_illegal_value_for_an_sdk_option_is_reported_as_typed(command):
    message = _refused(command, "record=a{b", "by", "host")
    assert message.startswith("Illegal value: record=a{b")
    assert "Illegal value: logging_level=x}" in _refused(command, "logging_level=x}", "by", "host")


@pytest.mark.parametrize("value", [
    "/etc/passwd", "../../../../../../etc/passwd", "local/../../../x.conf", "", "..",
])
def test_a_logging_configuration_outside_the_app_is_never_loaded(command, monkeypatch, value):
    # splunklib takes any path and hands it to logging's fileConfig, whose
    # parse error put the file's first line in search.log.
    from splunklib.searchcommands import environment
    loaded = []
    monkeypatch.setattr(environment, "configure_logging",
                        lambda *args: loaded.append(args) or (None, None))
    message = _refused(command, "logging_configuration=" + value, "by", "host")
    assert loaded == []
    assert message.startswith("Illegal value: logging_configuration=")
    assert message.endswith("(use a file name in the app's local or default folder).")


def test_a_logging_configuration_that_does_not_load_is_an_illegal_value(command, monkeypatch):
    # fileConfig raises RuntimeError (and KeyError and more), not ValueError:
    # splunklib let it out as a bare traceback with no message.
    from splunklib.searchcommands import environment

    def broken(*args):
        raise RuntimeError("logging.conf is invalid: {0} root:x:0:0")
    monkeypatch.setattr(environment, "configure_logging", broken)
    message = _refused(command, "logging_configuration=logging.conf", "by", "host")
    assert message == ("Illegal value: logging_configuration=logging.conf "
                       "(use a file name in the app's local or default folder).")


def test_a_logging_configuration_in_the_app_is_still_taken(command, monkeypatch):
    from splunklib.searchcommands import environment
    loaded = []
    monkeypatch.setattr(environment, "configure_logging",
                        lambda *args: loaded.append(args) or (command.logger, "x"))
    command.fieldnames = []
    command._refused_options = []
    _parse(command, "logging_configuration=fillcontinuous.logging.conf", "by", "host")
    assert loaded and loaded[0][1] == "fillcontinuous.logging.conf"
    assert command._refused_options == []


def test_the_options_the_command_and_the_sdk_take_are_still_taken(command):
    command.fieldnames = []
    _parse(command, "span=1h", "maxbuckets=10", "logging_level=DEBUG", "record=f", "by", "host")
    assert command.span == "1h" and command.maxbuckets == "10"
    command.prepare()
    assert command._max_buckets == 10


def test_a_value_with_an_equals_sign_stays_whole(command):
    command.fieldnames = []
    _parse(command, "fillvalue=a=b", "by", "host")
    assert command.fillvalue == "a=b"


def test_a_bare_field_name_is_not_an_option(command):
    command.fieldnames = []
    _parse(command, "by", "host", "sourcetype")
    assert command.fieldnames == ["by", "host", "sourcetype"]
    command.prepare()
    assert command._group_fields == ["host", "sourcetype"]


# The real script, through the SDK's protocol: the unit tests above stand in for
# splunkd, this one is the process splunkd would start. It is what showed that
# the crash came out of the SDK's own loop, before prepare() could run.
def _run_getinfo(tmp_path, *arguments, raw_args=None, env=None, sid="1"):
    return _run_metadata(tmp_path, {
        # Observed live: splunkd's args hold only what was typed after the
        # command name, with double quotes already removed.
        "args": list(arguments),
        "raw_args": list(arguments if raw_args is None else raw_args),
        "dispatch_dir": str(tmp_path), "earliest_time": "0", "latest_time": "0",
        "search": "x", "sid": sid, "username": "u", "app": "a",
        "maxresultrows": 50000, "splunk_version": "9.3.0"}, env=env)


def _run_metadata(tmp_path, searchinfo, env=None):
    import json
    import os
    import subprocess
    import sys

    script = os.path.join(os.path.dirname(fillcontinuous.__file__), "fillcontinuous.py")
    metadata = json.dumps(
        {"action": "getinfo", "preview": False, "searchinfo": searchinfo}).encode()
    run = subprocess.run(
        [sys.executable, script],
        input=b"chunked 1.0,%d,0\n" % len(metadata) + metadata,
        capture_output=True, timeout=60,
        # The SDK builds its own paths from SPLUNK_HOME, and from the current
        # directory without it: a test must never let it write into the tree.
        env=dict(os.environ, SPLUNK_HOME=str(tmp_path / "home"), **(env or {})),
        cwd=str(tmp_path),
    )
    reply = run.stdout.decode("utf-8", "replace")
    body = json.loads(reply[reply.index("{"):]) if "{" in reply else {}
    messages = [text for level, text in body.get("inspector", {}).get("messages", [])
                if level == "ERROR"]
    return run, messages


@pytest.mark.parametrize("arguments,expected", [
    (("span=1h", "maxbucket=10", "by", "host"), "did you mean maxbuckets?"),
    (("span=1h", "max{x}=10", "by", "host"), "max{x}=10"),
    (("span=1h", "maxbuckets=}{", "by", "host"), None),
    (("record=a{b", "by", "host"), "Illegal value: record=a{b (use false, or leave it out: recording is not supported)."),
    (("logging_configuration=/etc/passwd", "by", "host"),
     "Illegal value: logging_configuration=/etc/passwd (use a file name"),
    (("logging_configuration=../../../../../../../../etc/passwd", "by", "host"),
     "Illegal value: logging_configuration="),
])
def test_the_script_answers_a_wrong_option_with_one_readable_error(tmp_path, arguments, expected):
    run, messages = _run_getinfo(tmp_path, *arguments)
    assert b"Traceback" not in run.stderr, run.stderr.decode()
    assert b"root:" not in run.stderr + run.stdout, run.stderr.decode()
    assert len(messages) == 1, (messages, run.stderr.decode())
    if expected is None:
        assert "maxbuckets=" in messages[0]      # refused in prepare(), as before
    else:
        assert expected in messages[0]
        assert "fillcontinuous takes these options" in messages[0] or "Illegal" in messages[0]


# record= is splunklib's debugging switch. With a true value the SDK saved the
# search's job folder, session token included, under $SPLUNK_HOME, and then
# failed the search (item 397).
NOT_RECORDED = "(use false, or leave it out: recording is not supported)."


def _run_with_a_job_folder(tmp_path, *arguments):
    # info.csv is what makes the recording worth refusing: the SDK archives the
    # job folder with it, so there must be one for the old code to copy.
    (tmp_path / "info.csv").write_text("_auth_token\nnot-a-real-token\n", encoding="utf-8")
    run, messages = _run_getinfo(tmp_path, *arguments)
    home = tmp_path / "home"
    written = sorted(str(path.relative_to(home)) for path in home.rglob("*"))
    return run, messages, written


@pytest.mark.parametrize("arguments,typed", [
    (("record=true",), "true"),
    (("record=T",), "T"),
    (("record=1",), "1"),
    (("record=Y",), "Y"),
    (("record=yes",), "yes"),
    (("record=TRUE",), "TRUE"),
    # The last value used to win, so only one of these two orders recorded.
    (("record=f", "record=t"), "t"),
    (("record=t", "record=f"), "t"),
])
def test_the_script_refuses_to_record_and_writes_nothing(tmp_path, arguments, typed):
    run, messages, written = _run_with_a_job_folder(tmp_path, *arguments, "by", "host")
    assert written == []
    assert b"Traceback" not in run.stderr, run.stderr.decode()
    assert messages == ["Illegal value: record=%s %s" % (typed, NOT_RECORDED)], run.stderr.decode()
    assert run.returncode == 1, run.stderr.decode()


@pytest.mark.parametrize("value", ["false", "F", "0", "n", "No"])
def test_the_script_still_takes_a_false_record(tmp_path, value):
    run, messages, written = _run_with_a_job_folder(tmp_path, "record=" + value, "by", "host")
    assert (messages, written, run.returncode) == ([], [], 0), run.stderr.decode()


@pytest.mark.parametrize("value", ["", "maybe", " true"])
def test_an_unreadable_record_is_never_told_to_use_true(command, value):
    message = _refused(command, "record=" + value, "by", "host")
    assert message == "Illegal value: record=%s %s" % (value, NOT_RECORDED)
    assert command.record is False


def test_a_refused_record_leaves_the_sdks_recording_switched_off(command):
    # The SDK looks at command.record itself, after prepare().
    _refused(command, "record=true", "by", "host")
    assert command.record is False


@pytest.mark.parametrize("option", ["recrod=true", "Record=true", "recor=false"])
def test_a_misspelled_record_is_not_suggested(command, option):
    message = _refused(command, option, "by", "host")
    assert message == ("Unrecognized option: %s. fillcontinuous takes these options: %s."
                       % (option, OWN_OPTIONS))


def test_the_sdks_other_options_are_still_suggested(command):
    message = _refused(command, "loging_level=DEBUG", "by", "host")
    assert "(did you mean logging_level?)" in message


def test_a_group_field_on_no_row_is_one_readable_error_even_beside_a_brace(command):
    # The refusal lists the fields the rows have, which are data, not the
    # person's typing: a brace in one would raise inside str.format if the
    # message were the template, and the search would fail with a traceback.
    command.fieldnames = ["by", "zzzzzz"]
    command.span = "1h"
    command.prepare()

    command._finished = True
    rows = [
        {"_time": "0", "host": "A", "{x}": "1"},
        {"_time": "7200", "host": "B", "{x}": "3"},
    ]
    assert list(command.transform(iter(rows))) == []

    errors = [text for level, text in command.messages if level == "ERROR"]
    assert errors == [
        "fillcontinuous cannot group by zzzzzz: no row with a _time has that field, "
        "so it cannot tell series apart. The rows have: host, {x}."
    ], command.messages


# --- a quoted group-by name that holds a comma (#300) ----------------------

def _with_args(command, args, raw_args, fieldnames):
    import types
    command._metadata = types.SimpleNamespace(
        searchinfo=types.SimpleNamespace(args=args, raw_args=raw_args))
    command.fieldnames = fieldnames


def test_a_quoted_name_with_a_comma_stays_one_field(command):
    _with_args(command, ["span=1h", "by", "Region, Zone"],
               ["span=1h", "by", '"Region, Zone"'], ["by", "Region, Zone"])
    assert command._resolve_group_fields() == ["Region, Zone"]


def test_a_quoted_name_without_a_space_stays_one_field(command):
    _with_args(command, ["by", "Region,Zone"], ["by", '"Region,Zone"'],
               ["by", "Region,Zone"])
    assert command._resolve_group_fields() == ["Region,Zone"]


def test_a_quoted_name_may_be_listed_with_others(command):
    _with_args(command, ["by", "Cost Center,", "host"], ["by", '"Cost Center",', "host"],
               ["by", "Cost Center,", "host"])
    assert command._resolve_group_fields() == ["Cost Center", "host"]
    _with_args(command, ["by", "host,", "Region, Zone"], ["by", "host,", '"Region, Zone"'],
               ["by", "host,", "Region, Zone"])
    assert command._resolve_group_fields() == ["host", "Region, Zone"]


@pytest.mark.parametrize("raw_args", [None, "by", ["by"], ["by", "Region, Zone"]])
def test_without_usable_raw_args_the_comma_split_is_as_before(command, raw_args):
    # raw_args missing, of another length, or with no quotes to read: keep the
    # split of 1.1.17 rather than refuse a search that works today.
    _with_args(command, ["by", "Region, Zone"], raw_args, ["by", "Region, Zone"])
    assert command._resolve_group_fields() == ["Region", "Zone"]


def test_the_script_accepts_a_quoted_name_with_a_comma(tmp_path):
    # marker=Zone is refused during getinfo only when Zone is a group-by field,
    # which it is when "Region, Zone" is split at its comma: the one way the
    # real process shows, before any rows, how it read the name.
    run, messages = _run_getinfo(
        tmp_path, "span=1h", "marker=Zone", "by", "Region, Zone",
        raw_args=["span=1h", "marker=Zone", "by", '"Region, Zone"'])
    assert b"Traceback" not in run.stderr, run.stderr.decode()
    assert messages == [], messages


def test_the_script_without_the_quotes_still_splits_at_the_comma(tmp_path):
    run, messages = _run_getinfo(tmp_path, "span=1h", "marker=Zone", "by", "Region, Zone")
    assert b"Traceback" not in run.stderr, run.stderr.decode()
    assert len(messages) == 1 and "marker=Zone names a group-by field" in messages[0], messages


# ---------------------------------------------------------------------------
# Rows that are not on the span's grid get one warning (item 321)
# ---------------------------------------------------------------------------

OFF_GRID_WARNING = (
    "fillcontinuous: real rows at _time 1767225600 and 1767231000 are not a whole "
    "number of span=1h apart (1 such gap), so filled rows miss them. Run bin _time "
    "span=1h before stats, or match the span to the bin."
)


def _transform(command, rows, span=None):
    command.fieldnames = ["host"]
    if span is not None:
        command.span = span
    command.prepare()
    command._finished = True
    return list(command.transform(iter(rows)))


def _warnings(command):
    return [text for level, text in command.messages if level == "WARN"]


def test_rows_not_a_whole_span_apart_get_one_warning_and_the_same_rows(command):
    rows = [{"_time": "1767225600", "host": "a", "count": "1"},
            {"_time": "1767231000", "host": "a", "count": "1"}]
    out = _transform(command, rows, "1h")
    assert [(r["_time"], r["count"]) for r in out] == [
        ("1767225600", "1"), ("1767229200", "0"), ("1767231000", "1")]
    assert _warnings(command) == [OFF_GRID_WARNING]
    assert len(OFF_GRID_WARNING) < 256
    assert ("INFO", "fillcontinuous added 1 row(s) across 3 bucket(s) and 1 series.") \
        in command.messages


def test_unbinned_events_with_no_span_say_the_span_was_inferred(command):
    seconds = (1767240709, 1767246123, 1767250001, 1767253977, 1767262550, 1767270911)
    _transform(command, [{"_time": str(t), "host": "a"} for t in seconds])
    warnings = _warnings(command)
    assert len(warnings) == 1, warnings
    assert "(inferred)" in warnings[0] and "such gap" in warnings[0]
    assert warnings[0].endswith("or match the span to the bin.")


def test_rows_on_the_grid_get_no_warning(command):
    # The README's example: a missing hour is not off the grid.
    _transform(command, [{"_time": "1767225600", "host": "a"},
                         {"_time": "1767232800", "host": "a"}], "1h")
    assert _warnings(command) == []


def test_a_bucket_limit_error_is_the_only_message_not_this_warning(command):
    command.fieldnames = ["host"]
    command.span = "60"
    command.maxbuckets = "10"
    command.prepare()
    command._finished = True
    list(command.transform(iter([{"_time": "0", "host": "a"}, {"_time": "6030", "host": "a"}])))
    assert [level for level, _ in command.messages] == ["ERROR"]


def test_the_readme_quotes_the_off_grid_warning_word_for_word():
    import os
    readme = os.path.join(
        os.path.dirname(fillcontinuous.__file__), os.pardir, "README.md")
    with open(readme, encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    assert any("`%s`" % OFF_GRID_WARNING in line for line in lines)


# ---------------------------------------------------------------------------
# Spaces and empty strings survive the trip through splunkd (#415). Asserted on
# the text itself: a CSV reader reads " x " and x, or "" and nothing, alike.
# ---------------------------------------------------------------------------

def test_the_wire_quotes_edge_spaces_and_empty_strings_and_nothing_for_absent(command):
    command.fieldnames = ["host"]
    command.span = "1h"
    command.prepare()

    command._finished = True
    command._record_writer.write_records(command.transform(iter([
        {"_time": "0", "host": " a", "v": " x ", "e": "", "n": None},
        {"_time": "7200", "host": "", "v": "p", "e": "q", "n": None},
    ])))
    lines = command._record_writer._buffer.getvalue().split("\r\n")

    assert lines[0] == "_time,__mv__time,host,__mv_host,v,__mv_v,e,__mv_e,n,__mv_n"
    assert lines[1:-1] == [
        '0,,"",,0,,0,,0,',           # filled: the empty-string series
        '0,," a",," x ",,"",,,',     # real
        '3600,,"",,0,,0,,0,',
        '3600,," a",,0,,0,,0,',
        '7200,,"",,p,,q,,,',         # real
        '7200,," a",,0,,0,,0,',
    ]


def _run_search(tmp_path, bodies, *arguments, raw_args=None, sid="1", messages=False):
    """The real script, one getinfo then one execute chunk per body.

    Returns the body of every reply chunk that has one, and with ``messages``
    those and the ``(level, text)`` messages of all reply chunks. A body given
    as bytes is sent as it is.
    """
    import json
    import os
    import subprocess
    import sys

    script = os.path.join(os.path.dirname(fillcontinuous.__file__), "fillcontinuous.py")

    def chunk(metadata, body=""):
        metadata = json.dumps(metadata).encode()
        if isinstance(body, str):
            body = body.encode("utf-8")
        return b"chunked 1.0,%d,%d\n" % (len(metadata), len(body)) + metadata + body

    sent = chunk({"action": "getinfo", "preview": False, "searchinfo": {
        "args": list(arguments),
        "raw_args": list(arguments if raw_args is None else raw_args),
        "dispatch_dir": str(tmp_path), "earliest_time": "0", "latest_time": "0",
        "search": "x", "sid": sid, "username": "u", "app": "a",
        "maxresultrows": 50000, "splunk_version": "9.3.0"}})
    for number, body in enumerate(bodies, 1):
        sent += chunk({"action": "execute", "finished": number == len(bodies)}, body)
    run = subprocess.run(
        [sys.executable, script], input=sent, capture_output=True, timeout=60,
        env=dict(os.environ, SPLUNK_HOME=str(tmp_path / "home")), cwd=str(tmp_path),
    )
    assert b"Traceback" not in run.stderr, run.stderr.decode()

    replies, said, rest = [], [], run.stdout
    while rest:
        header, rest = rest.split(b"\n", 1)
        metadata_length, body_length = (int(n) for n in header.split(b" ", 1)[1].split(b",")[1:])
        body = rest[metadata_length:metadata_length + body_length]
        if metadata_length:
            inspector = json.loads(rest[:metadata_length]).get("inspector", {})
            said.extend(inspector.get("messages", []))
        rest = rest[metadata_length + body_length:]
        if body:
            replies.append(body.decode("utf-8"))
    return (replies, said) if messages else replies


_HEADER = '"_time",__mv__time,h,__mv_h,v,__mv_v\n'


def test_the_script_gives_back_spaces_empty_strings_and_absent_fields_as_they_came(tmp_path):
    rows = [
        '0,," a",," x ",',
        '0,,"",,"",',           # both empty strings
        '0,,,,,',               # both absent
        '0,,"a ",,"q""r",',
        '0,,a,,"a,b",',
    ]
    replies = _run_search(tmp_path, [_HEADER + "\n".join(rows) + "\n"], "span=1h", "by", "h")
    lines = "".join(replies).split("\r\n")
    assert lines[0] == "_time,__mv__time,h,__mv_h,v,__mv_v"
    assert sorted(lines[1:-1]) == sorted([
        '0,," a",," x ",',
        '0,,"",,"",',
        '0,,,,,',
        '0,,"a ",,"q""r",',
        '0,,a,,"a,b",',
    ])


def test_the_script_keeps_an_empty_string_in_every_input_chunk(tmp_path):
    replies = _run_search(tmp_path, [
        _HEADER + '0,,"",," x ",\n',
        _HEADER + '7200,,"",,"",\n',
    ], "span=1h", "by", "h")
    lines = "".join(replies).split("\r\n")
    assert lines[1:-1] == ['0,,"",," x ",', '3600,,"",,0,', '7200,,"",,"",']


def test_the_script_reads_a_multivalue_beside_an_empty_value(tmp_path):
    # splunkd was seen to send an unused __mv_ cell as nothing; were one sent as
    # "", the multivalue column must not replace the value with an empty list.
    replies = _run_search(tmp_path, [
        _HEADER + '0,,"a\nb",$a$;$b$,v,""\n',
    ], "span=1h", "by", "h")
    lines = "".join(replies).split("\r\n")
    assert lines[1:-1] == ['0,,"a\nb",$a$;$b$,v,']


# ---------------------------------------------------------------------------
# A NUL character in a row (#504). Python's csv reader refuses one before 3.11,
# so on Python 3.9 one such value stopped the whole search.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("sent,returned", [
    ('0,,a,,x\0y,', '0,,a,,x\0y,'),
    ('0,,a,,"x,\0""y",', '0,,a,,"x,\0""y",'),
    ('0,,a,,\0,', '0,,a,,\0,'),
    # A quoted cell that needs no quotes is written without them, as any other.
    ('0,,a,,"\0",', '0,,a,,\0,'),
    ('0,,a,,\0\0x\0,', '0,,a,,\0\0x\0,'),
    ('0,," a\0 ",," \0 ",', '0,," a\0 ",," \0 ",'),
    # Beside an empty string and an absent field, which are read a second time.
    ('0,,"",,x\0y,', '0,,"",,x\0y,'),
    ('0,,,,x\0y,', '0,,,,x\0y,'),
    ('0,,x\0y,,"",', '0,,x\0y,,"",'),
    # A multivalue field: both cells go back as they came.
    ('0,,a,,"x\0\ny",$x\0$;$y$', '0,,a,,"x\0\ny",$x\0$;$y$'),
], ids=["plain", "quoted", "only-a-nul", "quoted-only-a-nul", "several", "edge-spaces",
        "beside-empty", "beside-absent", "beside-empty-value", "multivalue"])
def test_the_script_gives_back_a_nul_in_a_value_as_it_came(tmp_path, sent, returned):
    replies = _run_search(tmp_path, [_HEADER + sent + "\n"], "span=1h", "by", "h")
    assert "".join(replies).split("\r\n")[1:-1] == [returned]


def test_the_script_keeps_a_nul_an_empty_string_and_an_absent_field_of_one_row(tmp_path):
    header = '"_time",__mv__time,h,__mv_h,v,__mv_v,empty,__mv_empty,absent,__mv_absent\n'
    # The second row has a value in both, so neither column is empty throughout.
    rows = ['0,,a,,x\0y,,"",,,', "3600,,a,,z,,p,,q,"]
    replies = _run_search(
        tmp_path, [header + "\n".join(rows) + "\n"], "span=1h", "by", "h")
    assert "".join(replies).split("\r\n")[1:-1] == rows


def test_the_script_keeps_a_nul_in_a_group_by_value_in_every_filled_row(tmp_path):
    replies = _run_search(
        tmp_path, [_HEADER + "0,,w\0b,,1,\n0,,w,,2,\n7200,,w\0b,,3,\n"],
        "span=1h", "by", "h")
    assert "".join(replies).split("\r\n")[1:-1] == [
        "0,,w,,2,", "0,,w\0b,,1,",
        "3600,,w,,0,", "3600,,w\0b,,0,",
        "7200,,w,,0,", "7200,,w\0b,,3,",
    ]


def test_the_script_keeps_a_nul_in_a_field_name(tmp_path):
    header = '"_time",__mv__time,h\0k,__mv_h\0k,v\0,__mv_v\0\n'
    replies = _run_search(
        tmp_path, [header + "0,,a,,1,\n7200,,a,,2,\n"], "span=1h", "by", "h\0k")
    lines = "".join(replies).split("\r\n")
    assert lines[:-1] == [
        "_time,__mv__time,h\0k,__mv_h\0k,v\0,__mv_v\0",
        "0,,a,,1,", "3600,,a,,0,", "7200,,a,,2,",
    ]


@pytest.mark.parametrize("first,second", [("x\0", "y"), ("x", "y\0")])
def test_the_script_keeps_a_nul_in_only_one_of_two_input_chunks(tmp_path, first, second):
    replies = _run_search(tmp_path, [
        _HEADER + "0,,a,,%s,\n" % first,
        _HEADER + "7200,,a,,%s,\n" % second,
    ], "span=1h", "by", "h")
    assert "".join(replies).split("\r\n")[1:-1] == [
        "0,,a,,%s," % first, "3600,,a,,0,", "7200,,a,,%s," % second]


def test_the_script_makes_no_nul_of_a_character_that_could_pass_for_one(tmp_path):
    # Replacement and private-use characters, controls, the last code point, and
    # the bytes of an encoded surrogate, which the SDK's decode turns into three
    # U+FFFD: so the surrogate the reader uses in a NUL's place cannot arrive.
    others = "\ufffd \ue000 \uf8ff \x01\x1a\x1f\x7f\x80 \U0010ffff \ufeff"
    body = (_HEADER + "0,,a,,x\0y,\n0,,b,,%s,\n0,,c,,@,\n" % others).encode("utf-8")
    replies = _run_search(
        tmp_path, [body.replace(b"@", b"\xed\xa0\x80")], "span=1h", "by", "h")
    assert "".join(replies).split("\r\n")[1:-1] == [
        "0,,a,,x\0y,", "0,,b,,%s," % others, "0,,c,,\ufffd\ufffd\ufffd,"]


def test_the_script_passes_through_a_time_that_holds_a_nul_with_the_warning(tmp_path):
    replies, said = _run_search(
        tmp_path, [_HEADER + "0\0,,a,,1,\n0,,a,,2,\n7200,,a,,3,\n"],
        "span=1h", "by", "h", messages=True)
    assert "".join(replies).split("\r\n")[1:-1] == [
        "0,,a,,2,", "3600,,a,,0,", "7200,,a,,3,", "0\0,,a,,1,"]
    assert [text for level, text in said if level == "WARN" and "no numeric _time" in text], said


@pytest.mark.parametrize("value,passes", [("y", 0), ("y\0", 2)])
def test_only_a_chunk_that_held_a_nul_gets_a_second_pass_over_its_records(
        command, monkeypatch, value, passes):
    # Ordinary results, which have none, are not made to pay for it.
    seen = []
    real = fillcontinuous.restore_nuls
    monkeypatch.setattr(fillcontinuous, "restore_nuls",
                        lambda record: seen.append(record) or real(record))
    body = "h,v\r\na,x\r\nb,%s\r\n" % value
    records = list(command._read_csv_records(io.StringIO(body)))
    assert [record["v"] for record in records] == ["x", value]
    assert len(seen) == passes


# ---------------------------------------------------------------------------
# The command asks splunkd for its group-by fields (#457)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("arguments,raw_args,wanted", [
    (("span=1h", "by", "host", "sourcetype"), None, ["_time", "host", "sourcetype"]),
    (("span=1h", "by=host,sourcetype"), None, ["_time", "host", "sourcetype"]),
    (("by", "_time,", "host"), None, ["_time", "host"]),
    (("by=b", "a", "b", "a"), None, ["_time", "b", "a"]),
    (("by", "Region, Zone"), ("by", '"Region, Zone"'), ["_time", "Region, Zone"]),
    # Typed names now go out in the getinfo reply, so none may break it.
    (("by", 'a"b}', "Gr\u00f6\u00dfe", "\ud800x"), None, ["_time", 'a"b}', "Gr\u00f6\u00dfe", "\ud800x"]),
    (("by", "x" * 5000), None, ["_time", "x" * 5000]),
])
def test_the_script_asks_splunkd_for_time_and_its_group_by_fields(
        tmp_path, arguments, raw_args, wanted):
    """Without it, splunkd left a field no other command named off the events."""
    import json

    run, messages = _run_getinfo(tmp_path, *arguments, raw_args=raw_args)
    assert not messages, messages
    reply = run.stdout.decode("utf-8")
    assert json.loads(reply[reply.index("{"):])["required_fields"] == wanted, reply


def test_prepare_sets_the_required_fields_from_the_parsed_group_by_list(command):
    command.by = "host"
    command.fieldnames = ["sourcetype"]
    command.prepare()
    assert command.configuration.required_fields == ["_time", "host", "sourcetype"]


# ---------------------------------------------------------------------------
# A quoted group-by name that holds an equals sign (#482)
# ---------------------------------------------------------------------------

def _typed(tmp_path, *raw_args):
    """The real script's answer to arguments as typed: (errors, required_fields).

    args is raw_args with the quotes removed, as splunkd sends the two.
    """
    import json

    from fillcontinuous_core import unquoted

    run, messages = _run_getinfo(
        tmp_path, *[unquoted(raw) for raw in raw_args], raw_args=raw_args)
    assert b"Traceback" not in run.stderr, run.stderr.decode()
    reply = run.stdout.decode("utf-8", "replace")
    body = json.loads(reply[reply.index("{"):])
    return messages, body.get("required_fields")


@pytest.mark.parametrize("raw_args,wanted", [
    (('by', '"a=b"'), ["a=b"]),
    (('by', '"a=b"', 'host'), ["a=b", "host"]),
    (('by', 'host,"a=b"'), ["host", "a=b"]),
    (('by', '"a=b",host'), ["a=b", "host"]),
    (('"a=b"',), ["a=b"]),
    (('host', '"a=b"'), ["host", "a=b"]),
    # by host,"a=b" as splunkd sends it: its refusals name the part after the
    # comma alone, so it splits there, whatever it does with the comma.
    (('by', 'host', ',', '"a=b"'), ["host", "a=b"]),
    (('by', '"a=b"', ',', 'host'), ["a=b", "host"]),
    # An option quoted whole beside it is still an option, and the quoted
    # comma of a neighbour must still not split.
    (('by', '"a=b",', '"Region, Zone"', '"span=1h"'), ["a=b", "Region, Zone"]),
    (('by', '"Region, Zone"', '"span=1h"', '"a=b"'), ["Region, Zone", "a=b"]),
    (('by', '"a=b, c"'), ["a=b, c"]),
])
def test_the_script_groups_by_a_quoted_name_with_an_equals_sign(tmp_path, raw_args, wanted):
    messages, required = _typed(tmp_path, *raw_args)
    assert messages == []
    assert required == ["_time"] + wanted


@pytest.mark.parametrize("name", ["=x", "a=b=c", "a{=}b", "\u00e9=\u65e5", "\ud800=x",
                                  "a=" + "b" * 5000])
def test_the_script_takes_a_hostile_quoted_name_with_an_equals_sign(tmp_path, name):
    messages, required = _typed(tmp_path, "by", '"%s"' % name)
    assert messages == []
    assert required == ["_time", name]


def test_the_script_fills_the_rows_of_a_field_with_an_equals_sign(tmp_path):
    header = '"_time",__mv__time,"a=b","__mv_a=b",v,__mv_v\n'
    replies = _run_search(
        tmp_path, [header + "0,,x,,1,\n7200,,x,,2,\n"],
        "span=1h", "by", "a=b", raw_args=["span=1h", "by", '"a=b"'])
    lines = "".join(replies).split("\r\n")
    assert lines[0] == "_time,__mv__time,a=b,__mv_a=b,v,__mv_v"
    assert lines[1:-1] == ["0,,x,,1,", "3600,,x,,0,", "7200,,x,,2,"]


@pytest.mark.parametrize("raw_args,said", [
    # A misspelt option keeps its suggestion however much of it is quoted.
    (('"maxbucket=10"', 'by', 'host'), "maxbucket=10 (did you mean maxbuckets?)"),
    (('maxbucket="10"', 'by', 'host'), "maxbucket=10 (did you mean maxbuckets?)"),
    (('"maxbucket"=10', 'by', 'host'), "maxbucket=10 (did you mean maxbuckets?)"),
    # No quoting reaches past the two refusals of the SDK's own options.
    (('"record=true"', 'by', 'host'), "Illegal value: record=true"),
    (('by', 'host', '"record=true"'), "Illegal value: record=true"),
    (('by', '"logging_configuration=/etc/passwd"'),
     "Illegal value: logging_configuration=/etc/passwd"),
    # An equals sign outside the quotes is not a field name.
    (('by', 'a=b'), "Unrecognized option: a=b."),
    (('by', 'a="b"'), "Unrecognized option: a=b."),
    (('by', '"a"=b'), "Unrecognized option: a=b."),
    # by= cannot send an option's name to the quoted form, which reads it as one.
    (('by=end=x',), "it reads as the end= option"),
    (('by="logging_level=1"', 'host'), "it reads as the logging_level= option"),
    # The SDK hands over one text at a time, so both spellings of one are refused.
    (('by', '"a=b"', 'a=b'), "Unrecognized options: a=b"),
    (('"a=b"', 'by', '"a=b"'), "Unrecognized options: a=b"),
])
def test_the_script_still_refuses_an_option_it_does_not_take(tmp_path, raw_args, said):
    messages, _ = _typed(tmp_path, *raw_args)
    assert len(messages) == 1 and said in messages[0], messages


# A single-quoted name that holds an equals sign (#484). Splunk leaves single
# quotes on and splits at the spaces and commas inside them, so the arguments
# below are the pieces the script is handed.
_QUOTE = " Single quotes do not group a name. Use double quotes: by %s."
_GENERAL = _QUOTE % '"Cost Center"'
_RENAME = (" To group by a field of that name, rename it before this command: "
           "in double quotes too it is read as the %s= option.")
_LIST = (" fillcontinuous takes these options: "
         "span, fillvalue, marker, start, end, maxbuckets, maxrows, by.")


@pytest.mark.parametrize("raw_args,message", [
    (("by", "'a=b'"), "'a=b'." + _QUOTE % '"a=b"'),
    (("by", "host", "'a=b'"), "'a=b'." + _QUOTE % '"a=b"'),
    (("by", "'a=b'", "host"), "'a=b'." + _QUOTE % '"a=b"'),
    (("by", "host", ",", "'a=b'"), "'a=b'." + _QUOTE % '"a=b"'),
    (("'a=b'",), "'a=b'." + _QUOTE % '"a=b"'),
    (("span=1h", "host", "'a=b'"), "'a=b'." + _QUOTE % '"a=b"'),
    # A name in pieces cannot be put back together: the general example.
    (("by", "'a=b", "c'"), "'a=b." + _GENERAL),
    (("by", "'a", "b=c'"), "b=c'." + _GENERAL),
    (("by", "'a=b", "c=d'"), "'a=b, c=d'." + _GENERAL),
    (("by", "'a=b"), "'a=b." + _GENERAL),
    # In double quotes this would be the option again, so it is renamed.
    (("by", "'end=x'"), "'end=x' (did you mean end?)." + _RENAME % "end"),
    (("by", "'record=x'"), "'record=x'." + _RENAME % "record"),
    (("'end=x'",), "'end=x' (did you mean end?)." + _RENAME % "end"),
    (("by", "'end=x", "y'"), "'end=x (did you mean end?)." + _RENAME % "end"),
    (("'span=1h'", "host"), "'span=1h' (did you mean span?)." + _RENAME % "span"),
    (("by", "'by=x'"), "'by=x' (did you mean by?)." + _RENAME % "by"),
    # It may be a misspelt option or a field: both are said.
    (("by", "'maxbucket=10'"),
     "'maxbucket=10' (did you mean maxbuckets?)." + _QUOTE % '"maxbucket=10"'),
    (("'maxbucket=10'", "host"),
     "'maxbucket=10' (did you mean maxbuckets?)." + _QUOTE % '"maxbucket=10"'),
    # Point 8: none of these gets past the refusal of the SDK's own options.
    (("by", "'record=true'"), "'record=true'." + _RENAME % "record"),
    (("by", "'a=b'", "record=true"), "'a=b'." + _QUOTE % '"a=b"'),
])
def test_the_script_says_to_use_double_quotes_for_a_single_quoted_name_with_an_equals_sign(
        tmp_path, raw_args, message):
    messages, _ = _typed(tmp_path, *raw_args)
    head = "Unrecognized options: " if ", " in message.split(".")[0] else "Unrecognized option: "
    assert messages == [head + message]


@pytest.mark.parametrize("raw_args,message", [
    # Before by, options stand: a misspelt one keeps its suggestion and the list.
    (("'maxbucket=10'", "by", "host"),
     "Unrecognized option: 'maxbucket=10' (did you mean maxbuckets?)." + _LIST),
    (("'a=b'", "by", "host"), "Unrecognized option: 'a=b'." + _LIST),
    # A plainly unknown option beside such a name is what the person is told of.
    (("maxbucket=10", "by", "'a=b'"),
     "Unrecognized options: maxbucket=10 (did you mean maxbuckets?), 'a=b'." + _LIST),
    # An equals sign outside the single quotes is an option's.
    (("by", "a='b'"), "Unrecognized option: a='b'." + _LIST),
    (("by", "'a'=b"), "Unrecognized option: 'a'=b." + _LIST),
    (("by", "host", "fillvalu='x'"),
     "Unrecognized option: fillvalu='x' (did you mean fillvalue?)." + _LIST),
    (("by", "'host'", "fillvalu='x'"),
     "Unrecognized option: fillvalu='x' (did you mean fillvalue?)." + _LIST),
    # A quote never closed does not claim the words after it.
    (("by", "'a", "b=c"), "Unrecognized option: b=c (did you mean by?)." + _LIST),
    # The same text typed where options stand is read as one there.
    (("'a=b'", "by", "'a=b'"), "Unrecognized options: 'a=b', 'a=b'." + _LIST),
    # The SDK's own option with a path is still an illegal value.
    (("by", "logging_configuration='/etc/passwd'"),
     "Illegal value: logging_configuration='/etc/passwd' "
     "(use a file name in the app's local or default folder)."),
])
def test_the_script_keeps_its_message_when_the_quoting_advice_does_not_apply(
        tmp_path, raw_args, message):
    messages, _ = _typed(tmp_path, *raw_args)
    assert messages == [message]


@pytest.mark.parametrize("name", [
    "a=" + "b" * 5000, "\u00e9=\u65e5" * 100, "a{0}={b}", "\ud800=x", "=x",
], ids=["long", "non-ascii", "braces", "surrogate", "no-name"])
def test_the_script_answers_a_hostile_single_quoted_name_with_its_advice(tmp_path, name):
    # _typed fails on a traceback. 30 names too: as many as fit, then a count.
    for count in (1, 30):
        messages, _ = _typed(tmp_path, "by", *["'%s'" % name] * count)
        assert len(messages) == 1, messages
        assert len(messages[0].encode("utf-8", "replace")) <= 255, messages
        assert re.search(r'Use double quotes: by "[^"]*"\.$', messages[0]), messages


def test_a_later_piece_of_a_single_quoted_name_that_starts_like_an_option_is_that_option(
        tmp_path):
    messages, _ = _typed(tmp_path, "by", "'x", "end=y'")
    assert len(messages) == 1
    assert messages[0].startswith("fillcontinuous end=y' is not epoch seconds."), messages


def test_the_script_refuses_a_single_quoted_path_for_the_sdks_logging_file(tmp_path):
    messages, _ = _typed(tmp_path, "by", "'logging_configuration=/etc/passwd'")
    assert len(messages) == 1
    assert messages[0].startswith(
        "Unrecognized option: 'logging_configuration=/etc/passwd' "
        "(did you mean logging_configuration?)."), messages
    assert messages[0].endswith(_RENAME % "logging_configuration"), messages


def test_single_quoted_names_from_the_parser_are_noted_as_such(command, monkeypatch):
    # In process, what the script tests above show of the real run: the
    # arguments are read once however many such texts there are.
    read = []
    real = fillcontinuous.single_quoted_equals_args
    monkeypatch.setattr(fillcontinuous, "single_quoted_equals_args",
                        lambda args: read.append(args) or real(args))
    args = ["by", "'a=b'", "'c=d'", "zzz=1"]
    _with_args(command, args, None, [])
    for arg in args[1:]:
        assert command._protocol_v2_option_parser(arg) == [arg]
    assert read == [args]
    assert command._refused_options == [
        ("single", "'a", "b'"), ("single", "'c", "d'"), ("unknown", "zzz", "1")]


@pytest.mark.parametrize("args", [None, "by 'a=b'", ["by", 5]])
def test_the_parser_takes_missing_or_wrong_args_for_no_single_quoted_name(command, args):
    _with_args(command, args, None, [])
    assert command._protocol_v2_option_parser("'a=b'") == ["'a=b'"]
    assert command._refused_options == [("unknown", "'a", "b'")]


@pytest.mark.parametrize("raw_args,named", [
    (('by', '"end=x"'), '"end=x" was read as the end= option'),
    (('span=1h', '"fillvalue=x"'), '"fillvalue=x" was read as the fillvalue= option'),
    (('by', '_time', '"end=x"'), '"end=x" was read as the end= option'),
    # Options typed as options: there is no field to speak of.
    (('span=1h',), "for example: fillcontinuous span=1h by host, sourcetype"),
    (('"span=1h"', 'by'), "for example: fillcontinuous span=1h by host, sourcetype"),
])
def test_the_script_says_why_a_quoted_name_like_an_option_is_no_group_field(
        tmp_path, raw_args, named):
    messages, _ = _typed(tmp_path, *raw_args)
    errors = [text for text in messages if "needs at least one group-by field" in text]
    assert len(errors) == 1 and named in errors[0], messages


@pytest.mark.parametrize("raw_args", [
    ('fillvalue="x=y"', 'by', 'host'),
    ('by', 'host', 'marker="was_x"', '"span=1h"'),
    ('"span"=1h', 'by', 'host'),
    ('by', 'host', '"span=1h"'),
])
def test_the_script_still_reads_a_quoted_option(tmp_path, raw_args):
    messages, required = _typed(tmp_path, *raw_args)
    assert messages == []
    assert required == ["_time", "host"]


@pytest.mark.parametrize("raw_args", [
    None,
    ["by"],
    ["by", "a=b"],                  # no quotes to read
    ["by", '"c=d"'],                # does not match args
])
def test_the_script_without_usable_raw_args_refuses_the_name_as_an_option(tmp_path, raw_args):
    import json

    searchinfo = {
        "args": ["by", "a=b"], "dispatch_dir": str(tmp_path), "earliest_time": "0",
        "latest_time": "0", "search": "x", "sid": "1", "username": "u", "app": "a",
        "maxresultrows": 50000, "splunk_version": "9.3.0"}
    if raw_args is not None:
        searchinfo["raw_args"] = raw_args
    run, messages = _run_metadata(tmp_path, searchinfo)
    assert b"Traceback" not in run.stderr, run.stderr.decode()
    assert len(messages) == 1 and "Unrecognized option: a=b." in messages[0], messages


def test_names_with_equals_from_the_parser_reach_the_group_by_list(command, monkeypatch):
    # In process, what the script tests above show of the real run: the quoting
    # is read once however many such names there are, and the names the parser
    # took are the ones that keep a quoted comma in their neighbour whole.
    read = []
    real = fillcontinuous.quoted_equals_args
    monkeypatch.setattr(fillcontinuous, "quoted_equals_args",
                        lambda *lists: read.append(lists) or real(*lists))
    args = ["by", "a=b", "Region, Zone", "c=d", "span=1h"]
    raw = ["by", '"a=b"', '"Region, Zone"', '"c=d"', '"span=1h"']
    _with_args(command, args, raw, [])
    for arg in args:
        result = command._protocol_v2_option_parser(arg)
        if len(result) == 1:
            command.fieldnames.append(result[0])
    assert len(read) == 1
    assert command._resolve_group_fields() == ["a=b", "Region, Zone", "c=d"]


def test_prepare_tells_by_with_an_options_name_to_rename(command):
    command.by = "end=x"
    assert "it reads as the end= option" in _prepare_message(command)


# ---------------------------------------------------------------------------
# Real-time searches (#486)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("sid", ["rt_1798683454.18", "1798683454.19"])
def test_the_reply_to_getinfo_holds_nothing_splunkd_does_not_know(tmp_path, sid):
    """run_in_preview sent here was logged by splunkd 10.6.1 as an unsupported metadata field."""
    import json

    run, messages = _run_getinfo(tmp_path, "span=1h", "by", "host", sid=sid)
    assert not messages, messages
    reply = run.stdout.decode("utf-8")
    assert json.loads(reply[reply.index("{"):]) == {"type": "events", "required_fields": ["_time", "host"]}


def _rt_window(command, tmp_path, sid, search_et=None, search_lt=None):
    """start=earliest end=latest in a search of this id, over one hour of rows two hours apart."""
    command.fieldnames = ["host"]
    command.span, command.start, command.end = "1h", "earliest", "latest"
    _with_info_csv(command, tmp_path, "", search_et=search_et, search_lt=search_lt)
    command._metadata.searchinfo.sid = sid
    # Once only: the parsed bounds replace the typed text.
    command.prepare()
    return _epochs(command, [T0, T0 + 7200])


def _infos(command):
    return [text for level, text in command.messages if level == "INFO"]


def test_a_real_time_search_is_told_it_gives_no_earliest_or_latest_time(command, tmp_path):
    """It said "(All time)" of a search over the last five minutes."""
    times = _rt_window(command, tmp_path, "rt_1.2")
    assert times == [T0, T0 + 3600, T0 + 7200]
    notes = _infos(command)
    assert fillcontinuous.all_time_note("start") not in notes, notes
    assert fillcontinuous.all_time_note("end") not in notes, notes
    assert ("fillcontinuous start=earliest: a real-time search gives the command no earliest "
            "time, so filling starts at the first bucket with data.") in notes
    assert ("fillcontinuous end=latest: a real-time search gives the command no latest "
            "time, so filling ends at the last bucket with data.") in notes
    assert all(len(text.encode("utf-8")) < 256 for text in notes), notes


def test_an_ordinary_all_time_search_is_told_it_has_no_earliest_or_latest_time(command, tmp_path):
    _rt_window(command, tmp_path, "1.2")
    notes = _infos(command)
    assert notes[:2] == [fillcontinuous.all_time_note("start"),
                         fillcontinuous.all_time_note("end")], notes
    assert not [text for text in notes if "real-time" in text], notes


def test_an_id_its_creator_began_with_rt_keeps_the_window_its_info_file_holds(command, tmp_path):
    """splunkd takes a chosen id such as rt_x for an ordinary search, which does have a window."""
    times = _rt_window(command, tmp_path, "rt_x", search_et=str(T0 - 3600), search_lt=str(T0 + 14400))
    assert times == [T0 + h * 3600 for h in range(-1, 4)]
    assert not [text for text in _infos(command) if "earliest" in text or "latest" in text]


def test_a_real_time_search_with_an_unreadable_info_file_stops_with_the_fix(command, tmp_path):
    """A file that cannot be read is not a search with no window."""
    command.fieldnames = ["host"]
    command.start = "earliest"
    _with_info_csv(command, tmp_path, None)
    command._metadata.searchinfo.sid = "rt_1.2"
    assert "info file could not be read" in _final_message(command)


def test_a_real_time_search_keeps_the_session_token_out_of_its_replies(tmp_path):
    with open(str(tmp_path / "info.csv"), "w", newline="", encoding="utf-8") as handle:
        handle.write("_sid,_auth_token\r\nrt_1.2,SECRET-SESSION-TOKEN\r\n")
    replies = _run_search(tmp_path, ['"_time",__mv__time,h,__mv_h\n%d,,a,\n%d,,a,\n' % (T0, T0 + 7200)],
                          "span=1h", "start=earliest", "end=latest", "by", "h", sid="rt_1.2")
    assert replies and str(T0 + 3600) in replies[-1], replies
    assert "SECRET-SESSION-TOKEN" not in "".join(replies)
