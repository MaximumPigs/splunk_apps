"""Unit tests for the fillcontinuous gap-filling logic.

These exercise the pure core only, so they run without Splunk or splunklib.
"""

import collections
import contextlib
import csv
import io
import itertools
import random
import re
import signal
import time

import pytest

from fillcontinuous_core import (
    _CALENDAR_MULTIPLES,
    _CALENDAR_UNITS,
    _first_day_of_month,
    _inferred_spans,
    _month_of_day,
    DEFAULT_MAX_BUCKETS,
    DEFAULT_MAX_ROWS,
    ClockSpan,
    FillContinuousError,
    all_time_note,
    bare_field_tokens,
    build_calendar_grid,
    build_grid,
    check_group_fields_present,
    check_marker,
    check_range_bound,
    check_range_order,
    csv_line,
    field_names,
    fill,
    mark_empty_values,
    restore_empty_values,
    hide_nuls,
    restore_nuls,
    infer_span,
    is_search_bound,
    off_grid_gaps,
    off_grid_message,
    parse_field_list,
    parse_field_name,
    parse_limit,
    no_group_field_message,
    parse_range_bound,
    parse_span,
    parse_splunk_tz,
    quoted_equals_args,
    search_bound,
    single_quoted_equals_args,
    is_bare_file_name,
    refused_options_message,
    shown,
    span_text,
    split_field_token,
    no_time_message,
    too_many_buckets_message,
    unquoted,
)

HOUR = 3600.0


# ---------------------------------------------------------------------------
# parse_span
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("30s", 30.0),
    ("30", 30.0),
    ("5m", 300.0),
    ("5min", 300.0),
    ("5minutes", 300.0),
    ("1h", 3600.0),
    ("2hr", 7200.0),
    ("1d", 86400.0),
    ("1w", 604800.0),
    ("100ms", 0.1),
    ("  1H  ", 3600.0),
])
def test_parse_span_accepts_fixed_width_units(text, expected):
    assert parse_span(text) == expected


def test_parse_span_takes_the_microsecond_spans_the_off_grid_warning_writes():
    # The warning names an inferred span of 100us; giving it back as span= must
    # work, and land on the 0.0001 that bin's 100us rows are apart, not on
    # 100 * 0.000001 = 9.999999999999999e-05.
    from fillcontinuous_core import span_text
    assert parse_span("100us") == 0.0001
    assert parse_span("250us") == 0.00025
    assert parse_span("1us") == 0.000001
    assert parse_span("2156123457us") == 2156.123457
    for span in (0.0001, 0.0004, 0.0015, 2156.123457, 1.000001):
        assert parse_span(span_text(span)) == span, span


def test_parse_span_names_us_among_the_units_it_takes():
    with pytest.raises(FillContinuousError) as excinfo:
        parse_span("5ns")
    assert "Supported units are us, ms," in str(excinfo.value)
    assert "h, d, w, mon, q and y." in str(excinfo.value)


# Calendar spans (#435). The multiples are those bin makes: on the dev Splunk it
# gave no rows for any other.
_BIN_MONTHS = (1, 2, 3, 4, 6, 12)
_BIN_QUARTERS = (1, 2, 4)
_CALENDAR_ENDING = (
    "Use 1, 2, 3, 4, 6 or 12 with mon, 1, 2 or 4 with q, or 1 to 70 with y, "
    "for example span=1mon.")


# Written out, not read from the command, so a unit it lost would be noticed.
_UNIT_SPELLINGS = {"mon": ["mon", "month", "months"],
                   "q": ["q", "qtr", "qtrs", "quarter", "quarters"],
                   "y": ["y", "year", "years", "yr", "yrs"]}


def test_the_calendar_units_and_multiples_are_the_ones_bin_takes():
    assert _CALENDAR_UNITS == {
        unit: kind for kind, units in _UNIT_SPELLINGS.items() for unit in units}
    assert {kind: list(multiples) for kind, (_, multiples) in _CALENDAR_MULTIPLES.items()} == {
        "mon": list(_BIN_MONTHS), "q": list(_BIN_QUARTERS), "y": list(range(1, 71))}


@pytest.mark.parametrize("kind,counts,months", [
    ("mon", _BIN_MONTHS, 1), ("q", _BIN_QUARTERS, 3), ("y", range(1, 71), 12)])
def test_parse_span_takes_every_calendar_span_bin_makes(kind, counts, months):
    for unit in _UNIT_SPELLINGS[kind]:
        for count in counts:
            for typed in ("%d%s" % (count, unit), " 0%d %s " % (count, unit.upper())):
                span = parse_span(typed)
                assert span.text == "%d%s" % (count, kind), typed
                assert span.months == count * months, typed
                assert span.years == (kind == "y"), typed


@pytest.mark.parametrize("typed", [
    "0mon", "000q", "5mon", "7mon", "11mon", "13mon", "24mon", "36month", "3q", "5quarters",
    "8q", "71y", "100years", "1.5mon", "1.0mon", "1.0q", "2.5y",
    "\u0661mon", "\u0660" + "1mon", "9" * 400 + "mon", "9" * 6000 + "q",
    "\u0663" * 300 + "mon", "\U0001d7d7" * 300 + "y",
], ids=lambda typed: ascii(typed[:8]))
def test_parse_span_refuses_a_calendar_span_bin_does_not_make(typed):
    text = _refusal(parse_span, typed)
    assert text.startswith("Span '"), text
    assert "is not a calendar span Splunk's bin makes." in text, text
    assert text.endswith(_CALENDAR_ENDING), text
    assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)


def test_parse_span_reads_bare_m_as_minutes_not_months():
    assert parse_span("1m") == 60.0


# Written out, not read from the command, so a unit it lost would be noticed.
_FIXED_SPELLINGS = [
    "us", "ms", "cs", "ds",
    "s", "sec", "secs", "second", "seconds",
    "m", "min", "mins", "minute", "minutes",
    "h", "hr", "hrs", "hour", "hours",
    "d", "day", "days", "w", "week", "weeks"]


@pytest.mark.parametrize(
    "unit", _FIXED_SPELLINGS + [unit for units in _UNIT_SPELLINGS.values() for unit in units])
def test_a_unit_alone_is_one_of_that_unit(unit):
    # Item 520: bin reads span=h as 1h. Equality alone would not see h turned
    # into a plain float, which follows local midnight at 24h and more.
    one = parse_span("1" + unit)
    for typed in (unit, unit.upper(), unit.title(), " %s " % unit):
        alone = parse_span(typed)
        assert alone == one and type(alone) is type(one), (typed, alone, one)


@pytest.mark.parametrize("text", [
    "", " ", "   ", "-h", ".h", "+h", "h1", "h d", "1 h d", "h.", "\u00b5s", "-5m", "1.2.3h"])
def test_parse_span_refuses_text_that_is_not_a_number_or_unit(text):
    refused = _refusal(parse_span, text)
    assert refused.startswith("Could not read span '"), refused
    assert refused.endswith("for example 30s, 5m, 1h or 1d."), refused


@pytest.mark.parametrize("text", ["abc", "x", "ns", "hh", "auto"])
def test_parse_span_refuses_a_word_that_is_no_unit_and_lists_the_units(text):
    refused = _refusal(parse_span, text)
    assert refused.startswith("Unknown span unit '%s' in '%s'." % (text, text)), refused
    assert "Supported units are us, ms," in refused, refused
    assert refused.endswith("h, d, w, mon, q and y."), refused


@pytest.mark.parametrize("start", ["", "1", "h", "1h"])
def test_parse_span_reads_a_long_run_of_spaces_in_linear_time(start):
    # A number, spaces and then no unit was tried at every split of the spaces:
    # 2.6 s of CPU for 20,000 of them, four times that for twice as many.
    spaces = " " * 40000
    started = time.process_time()
    assert _refusal(parse_span, start + spaces + "!").startswith("Could not read span '")
    if start:
        assert parse_span(spaces + start + spaces) == parse_span(start)
    assert time.process_time() - started < 1.0


@pytest.mark.parametrize("text", ["", "abc", "1x", "-5m", "1.2.3h"])
def test_parse_span_rejects_unparseable_input(text):
    with pytest.raises(FillContinuousError):
        parse_span(text)


def test_parse_span_rejects_zero():
    with pytest.raises(FillContinuousError):
        parse_span("0s")


def test_parse_span_requires_a_value():
    with pytest.raises(FillContinuousError):
        parse_span(None)


# ---------------------------------------------------------------------------
# infer_span
# ---------------------------------------------------------------------------

def test_infer_span_picks_the_most_common_gap():
    # Three 100s gaps and one 500s gap: the common cadence wins.
    assert infer_span([0, 100, 200, 300, 800]) == 100


def test_infer_span_breaks_ties_toward_the_smaller_span():
    # One 100s gap and one 200s gap; under-filling would be the worse error.
    assert infer_span([0, 100, 300]) == 100


def test_infer_span_needs_two_distinct_times():
    assert infer_span([500]) is None
    assert infer_span([500, 500, 500]) is None
    assert infer_span([]) is None


# ---------------------------------------------------------------------------
# Sparse rows: the smallest gap, where every other gap is a multiple of it
# (item 450)
# ---------------------------------------------------------------------------

# Rows binned at 1h with gaps mostly of two hours: the old rule read 2h.
SPARSE_HOURS = (0, 2, 4, 5, 7, 10, 12, 13)
BASE = 1767225600


def _hour_rows(hours, hosts=("a",)):
    return [{"_time": str(BASE + hour * 3600), "host": host, "count": "1"}
            for hour in hours for host in hosts]


def test_sparse_hourly_rows_are_read_as_hourly():
    result = fill(_hour_rows(SPARSE_HOURS, ("a", "b")), ["host"])
    assert result.span == HOUR
    assert (result.bucket_count, len(result.records)) == (14, 28)
    assert result.off_grid_count == 0
    assert result == fill(_hour_rows(SPARSE_HOURS, ("a", "b")), ["host"], span=HOUR)


@pytest.mark.parametrize("width", [86400.0, 604800.0], ids=["days", "weeks"])
def test_sparse_daily_and_weekly_rows_are_read_at_their_own_width(width):
    times = [BASE + n * width for n in ((0, 1, 3, 5, 7) if width == 86400 else (0, 1, 5, 9))]
    result = fill(_day_rows(times), ["host"])
    assert result.span == width
    assert result.bucket_count == (8 if width == 86400 else 10)
    assert result.off_grid_count == 0
    assert result == fill(_day_rows(times), ["host"], span=width)


@pytest.mark.parametrize("zone", ["london", None])
def test_sparse_local_days_across_a_clock_change_are_read_as_days(zone):
    offset = parse_splunk_tz(_captured_tz(zone)) if zone else None
    # Gaps of one day, two, two days and an hour (the clocks go back) and two.
    times = [LONDON[("oct", d)] for d in (22, 23, 25, 27)] + [LONDON_OCT_29]
    result = fill(_day_rows(times), ["host"], utc_offset=offset)
    assert result.span == DAY
    assert _filled(result) == [LONDON[("oct", d)] for d in (24, 26, 28)]
    assert result.off_grid_count == 0


@pytest.mark.parametrize("zone", ["london", None])
def test_a_gap_that_only_looks_like_a_clock_change_day_is_still_a_multiple(zone):
    offset = parse_splunk_tz(_captured_tz(zone)) if zone else None
    # Rows binned at 50m. The 25 hours over the night the clocks go back are a
    # day on the local clock, which 50m does not divide, but 30 whole buckets.
    first = LONDON[("oct", 25)]
    times = [first + n * 3000 for n in (0, 30, 31, 33, 35, 37)]
    result = fill(_day_rows(times), ["host"], utc_offset=offset)
    assert result.span == 3000
    assert result.bucket_count == 38
    assert result.off_grid_count == 0


def test_gaps_with_no_smallest_divisor_keep_the_most_common_one():
    result = fill(_hour_rows((0, 2, 4, 7)), ["host"])
    assert result.span == 2 * HOUR
    assert result.off_grid_count == 1


@pytest.mark.parametrize("times,span", [
    # Unbinned events: a one-second gap divides every other whole-second gap.
    ([0, 1, 300, 600, 900], 300),
    ([0, 0.5, 10.5, 20.5], 10),
    ([0, 1, 11, 21], 10),
    ([0, 2, 12, 22], 2),
], ids=["unbinned", "half-second", "one-second", "two-seconds"])
def test_a_smallest_gap_of_one_second_or_less_is_not_used(times, span):
    assert infer_span([BASE + moment for moment in times]) == span


@pytest.mark.parametrize("minutes,span", [
    # 500 one-minute buckets over 5 row times are 100 for each; 501 are not.
    ((0, 1, 201, 401, 499), 60),
    ((0, 1, 201, 401, 500), 200 * 60),
], ids=["at-the-limit", "one-over"])
def test_a_smallest_gap_needing_over_100_buckets_for_each_row_time_is_not_used(minutes, span):
    assert infer_span([BASE + minute * 60 for minute in minutes]) == span


def test_no_width_is_offered_for_a_single_time():
    assert _inferred_spans([500, 500]) == []


def test_times_too_far_apart_to_count_are_still_refused_by_the_width_between_them():
    # A width can be read (the two gaps), so it is the bucket limit that refuses.
    with pytest.raises(FillContinuousError) as excinfo:
        fill(_day_rows([-1.7e308, 0, 1.7e308]), ["host"])
    assert str(excinfo.value).startswith("fillcontinuous inferred span="), str(excinfo.value)


def test_gaps_whose_total_overflows_keep_the_most_common_one():
    assert infer_span([-1.7e308, -1.6e308, 0, 1.6e308]) == 1.6e308


@pytest.mark.parametrize("limit,span,buckets", [(14, HOUR, 14), (13, 2 * HOUR, 9)])
def test_the_smaller_width_is_used_only_when_it_fits_maxbuckets(limit, span, buckets):
    result = fill(_hour_rows(SPARSE_HOURS), ["host"], max_buckets=limit)
    assert (result.span, result.bucket_count) == (span, buckets)
    # The wider span leaves rows off its grid, so the search warns as it did.
    assert result.off_grid_count == (0 if span == HOUR else 3)


@pytest.mark.parametrize("limit,span,rows", [(28, HOUR, 28), (27, 2 * HOUR, 18)])
def test_the_smaller_width_is_used_only_when_it_fits_maxrows(limit, span, rows):
    result = fill(_hour_rows(SPARSE_HOURS, ("a", "b")), ["host"], max_rows=limit)
    assert (result.span, len(result.records)) == (span, rows)


@pytest.mark.parametrize("bound", [
    {"range_start": BASE - 150000 * HOUR}, {"range_end": BASE + 150013 * HOUR},
], ids=["start", "end"])
def test_a_far_bound_that_only_the_wider_span_reaches_still_returns_rows(bound):
    result = fill(_hour_rows(SPARSE_HOURS), ["host"], **bound)
    assert result.span == 2 * HOUR
    assert 75000 < result.bucket_count < DEFAULT_MAX_BUCKETS


@pytest.mark.parametrize("bound", [
    {"range_start": BASE - 10 * HOUR}, {"range_end": BASE + 24 * HOUR},
], ids=["start", "end"])
def test_rows_that_start_or_end_add_count_towards_maxrows_at_the_smaller_width(bound):
    # 24 hourly buckets for two hosts pass 40 rows; 2h ones do not.
    result = fill(_hour_rows(SPARSE_HOURS, ("a", "b")), ["host"], max_rows=40, **bound)
    assert result.span == 2 * HOUR
    assert len(result.records) <= 40
    assert fill(_hour_rows(SPARSE_HOURS, ("a", "b")), ["host"], **bound).span == HOUR


@pytest.mark.parametrize("limits,said", [
    ({"max_buckets": 8}, "fillcontinuous inferred span=2h from the gaps between rows"),
    ({"max_rows": 17}, "fillcontinuous inferred span=2h from the rows;"),
], ids=["buckets", "rows"])
def test_when_neither_width_fits_the_refusal_names_the_most_common_gap(limits, said):
    with pytest.raises(FillContinuousError) as excinfo:
        fill(_hour_rows(SPARSE_HOURS, ("a", "b")), ["host"], **limits)
    assert str(excinfo.value).startswith(said), str(excinfo.value)


# ---------------------------------------------------------------------------
# build_grid
# ---------------------------------------------------------------------------

def test_build_grid_fills_interior_gaps():
    assert build_grid([0, 300], 100) == [0, 100, 200, 300]


def test_build_grid_leaves_contiguous_times_alone():
    assert build_grid([0, 100, 200], 100) == [0, 100, 200]


def test_build_grid_deduplicates_and_orders_input():
    assert build_grid([200, 0, 200, 100], 100) == [0, 100, 200]


def test_build_grid_preserves_irregular_real_boundaries():
    # A daylight-saving day is 23 hours, not 24. Both real timestamps must
    # survive untouched, and no bogus bucket may be wedged between them.
    day = 86400.0
    times = [0, day, day + 23 * HOUR]
    assert build_grid(times, day) == times


DAY = 86400.0
WEEK = 604800.0


def test_build_grid_adds_no_bucket_beside_a_25_hour_day():
    # Europe/London leaves summer time on 2026-10-25: the day is 25 hours, so the
    # next local midnight is 90000s on, not 86400s. 1792796400 / 1792882800 /
    # 1792972800 are the real bucket times Splunk returned for 24, 25 and 26 Oct.
    assert build_grid([0, DAY, DAY + 25 * HOUR], DAY) == [0, DAY, DAY + 25 * HOUR]
    real = [1792796400, 1792882800, 1792972800]
    assert build_grid(real, DAY) == real


def test_build_grid_places_a_missing_day_after_a_25_hour_day_on_local_midnight():
    # The 26th has no data: its bucket is the local midnight, 1792972800, not
    # 24 hours after the 25th (1792969200, the evening before).
    times = [1792796400, 1792882800, 1793059200]
    assert build_grid(times, DAY) == [1792796400, 1792882800, 1792972800, 1793059200]
    assert build_grid([0, DAY, 262800], DAY) == [0, DAY, 176400, 262800]


def test_build_grid_counts_a_missing_day_across_a_23_hour_day():
    # Spring: the day is 23 hours, so one missing day sits 82800s on, not 86400s.
    assert build_grid([0, 169200], DAY) == [0, 82800, 169200]


def test_build_grid_places_a_run_of_missing_days_from_the_nearer_real_row():
    # The results cannot show on which day of the run the clocks changed, so
    # the first half steps on from the earlier row and the rest back from the
    # later one (README: at most half the filled rows an hour off).
    assert build_grid([0, 4 * DAY + HOUR], DAY) == [
        0, DAY, 2 * DAY + HOUR, 3 * DAY + HOUR, 4 * DAY + HOUR]
    assert build_grid([0, 4 * DAY - HOUR], DAY) == [
        0, DAY, 2 * DAY - HOUR, 3 * DAY - HOUR, 4 * DAY - HOUR]
    # A single missing day is placed from the later row: right when the day
    # with data was the 25-hour one, an hour off when the missing day was.
    assert build_grid([0, 2 * DAY + HOUR], DAY) == [0, DAY + HOUR, 2 * DAY + HOUR]


def test_build_grid_handles_a_169_hour_week():
    assert build_grid([0, 608400], WEEK) == [0, 608400]
    assert build_grid([0, 1213200], WEEK) == [0, 608400, 1213200]


def test_build_grid_sub_day_spans_keep_stepping_forward():
    # Sub-day spans are not aligned to local time, so they never get the rule.
    assert build_grid([0, 250], 100) == [0, 100, 200, 250]
    assert build_grid([0, 9000], HOUR) == [0, 3600, 7200, 9000]


def test_build_grid_day_gap_beyond_a_clock_shift_steps_forward():
    # 28 hours is off a whole day by four hours, more than any clock change.
    assert build_grid([0, 100800], DAY) == [0, 86400, 100800]


def test_build_grid_clock_shift_gap_still_trips_the_bucket_guard():
    with pytest.raises(FillContinuousError):
        build_grid([0, DAY * 200000 + HOUR], DAY)


def test_fill_adds_no_row_beside_a_25_hour_day():
    records = [
        _record(0, "A", "x", 1), _record(0, "B", "x", 2),
        _record(86400, "A", "x", 3), _record(86400, "B", "x", 4),
        _record(176400, "A", "x", 5), _record(176400, "B", "x", 6),
    ]
    result = fill(records, ["host", "sourcetype"], span=DAY)
    assert result.bucket_count == 3
    assert result.filled_count == 0
    assert not [r for r in result.records if r["_time"] == "172800"]
    assert len(result.records) == 6


def test_build_grid_fills_partial_gaps_without_overshooting():
    # A 250s gap at span 100 fits two synthetic buckets; the third would land
    # on or past the real timestamp, so it is not emitted.
    assert build_grid([0, 250], 100) == [0, 100, 200, 250]


def test_build_grid_extends_backwards_to_range_start():
    assert build_grid([300], 100, range_start=0) == [0, 100, 200, 300]


def test_build_grid_extends_forwards_to_range_end():
    # range_end is exclusive, like a search's latest time (item 268).
    assert build_grid([0], 100, range_end=300) == [0, 100, 200]
    assert build_grid([0], 100, range_end=301) == [0, 100, 200, 300]


def test_build_grid_ignores_a_range_inside_the_observed_data():
    assert build_grid([0, 100], 100, range_start=50, range_end=75) == [0, 100]


def test_build_grid_returns_empty_for_no_times():
    assert build_grid([], 100) == []


def test_build_grid_enforces_max_buckets():
    with pytest.raises(FillContinuousError) as excinfo:
        build_grid([0, 10000], 1, max_buckets=100)
    # Below the default, raising maxbuckets works, so the advice names the
    # ceiling that stops it being over-followed.
    assert "raise maxbuckets (up to %d)" % DEFAULT_MAX_BUCKETS in str(excinfo.value)


def test_build_grid_at_the_default_limit_does_not_suggest_raising_maxbuckets():
    # maxbuckets cannot exceed the default, so at the default the only fixes are
    # a wider span or a narrower range. A finite range is used here: an infinite
    # one is rejected earlier, for a different reason (see the non-finite tests).
    with pytest.raises(FillContinuousError) as excinfo:
        build_grid([0], 60, range_end=60 * 200000)
    message = str(excinfo.value)
    assert "maxbuckets" not in message
    assert "%d time buckets" % DEFAULT_MAX_BUCKETS in message
    assert "Widen the span" in message


# An inferred span is one the person never typed, so the refusal says where it
# came from and where the fix goes (item 322). splunkd cuts the text at 256.

# Rows at random millisecond times: the most common gap is a fraction of a second.
_UNBINNED = [0.0, 0.827, 1.654, 100000.0]
_BIN_ADVICE = "Bin the rows first, for example bin _time span=1h, or give span="


def test_an_inferred_span_that_needs_too_many_buckets_says_it_was_inferred_and_to_bin():
    rows = [{"_time": str(t), "host": "a"} for t in _UNBINNED]
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"], max_buckets=1000)
    text = str(excinfo.value)
    assert text.startswith("fillcontinuous inferred span=827ms from the gaps between rows"), text
    assert "more than 1000 time buckets" in text, text
    assert "bin _time span=1h" in text and "give span=" in text, text
    # Below the default, raising maxbuckets is still a fix the person can use.
    assert text.endswith("or raise maxbuckets (up to %d)." % DEFAULT_MAX_BUCKETS), text
    assert len(text) < 256, (len(text), text)


def test_an_inferred_span_at_the_default_limit_does_not_suggest_raising_maxbuckets():
    rows = [{"_time": "0", "host": "a"}, {"_time": "1", "host": "a"},
            {"_time": "2", "host": "a"}, {"_time": str(10 ** 6), "host": "a"}]
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"])
    text = str(excinfo.value)
    assert text == ("fillcontinuous inferred span=1s from the gaps between rows, which "
                    "needs more than %d time buckets from 0 (1970-01-01 00:00:00 UTC) to "
                    "1000000 (1970-01-12 13:46:40 UTC). %s." % (DEFAULT_MAX_BUCKETS, _BIN_ADVICE)), text


def test_a_span_that_was_given_keeps_its_bucket_limit_wording():
    with pytest.raises(FillContinuousError) as excinfo:
        fill([{"_time": "0", "host": "a"}, {"_time": str(10 ** 6), "host": "a"}],
             ["host"], span=1)
    text = str(excinfo.value)
    assert text.startswith("Filling this range at span=1 would need more than"), text
    assert "inferred" not in text, text


def test_an_inferred_span_with_a_far_range_start_is_worded_the_same():
    # The leading buckets are refused by their own branch of build_grid.
    with pytest.raises(FillContinuousError) as excinfo:
        build_grid([0, 1], 1, range_start=-1e12, inferred=True)
    assert str(excinfo.value).startswith("fillcontinuous inferred span=1s"), str(excinfo.value)


def test_an_inferred_span_that_needs_too_many_rows_says_it_was_inferred_and_to_bin():
    rows = [{"_time": str(t), "host": h} for t in (0, 1, 2, 3) for h in "abc"]
    rows.append({"_time": "10", "host": "a"})
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"], max_rows=10)
    text = str(excinfo.value)
    assert text.startswith("fillcontinuous inferred span=1s from the rows;"), text
    assert "11 bucket(s) across 3 series would produce 33 rows, over the 10 row limit" in text, text
    assert text.endswith("Bin the rows first, for example bin _time span=1h, give span=, "
                         "or group by fewer fields."), text
    assert len(text) < 256, (len(text), text)


def test_a_span_that_was_given_keeps_its_row_limit_wording():
    rows = [{"_time": str(t), "host": h} for t in (0, 1, 2) for h in "abc"]
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"], span=1, max_rows=5)
    assert "inferred" not in str(excinfo.value), str(excinfo.value)
    assert str(excinfo.value).endswith("group by fewer or lower-cardinality fields.")


@pytest.mark.parametrize("span", [1e300, 123456.789, 0.0004, 1e-300, 1.5e-7, 3599.999,
                                  3600.0, 86400.0, 604800.0 * 3])
@pytest.mark.parametrize("limit", [DEFAULT_MAX_BUCKETS, 1, 99999])
def test_the_inferred_bucket_message_is_under_256_with_hostile_spans_and_the_advice_last(span, limit):
    from fillcontinuous_core import too_many_buckets_message
    text = too_many_buckets_message(span, limit, True)
    assert len(text) < 256, (len(text), text)
    assert text.startswith("fillcontinuous inferred span="), text
    if span < 3600:
        assert text.index("inferred") < text.index("bin _time"), text
        tail = "or give span=." if limit == DEFAULT_MAX_BUCKETS else "(up to 100000)."
    else:
        assert "bin _time" not in text, text
        tail = ("Give a wider span= or narrow the time range." if limit == DEFAULT_MAX_BUCKETS
                else "or raise maxbuckets (up to 100000).")
    assert text.endswith(tail), text
    assert "{" not in text and "%" not in text, text


# Rows already at the example's 1h, or wider, were binned: binning them at 1h
# again leaves the span as it is or makes it finer, so that advice would not help.

def test_an_inferred_span_of_an_hour_or_more_over_the_bucket_limit_advises_a_wider_span():
    rows = [{"_time": str(h * 7200), "host": "a"} for h in range(12)]
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"], max_buckets=5)
    assert str(excinfo.value) == (
        "fillcontinuous inferred span=2h from the gaps between rows, which needs more "
        "than 5 time buckets from 0 (1970-01-01 00:00:00 UTC) to 79200 (1970-01-01 "
        "22:00:00 UTC). Give a wider span=, narrow the time range, or raise "
        "maxbuckets (up to 100000)."), str(excinfo.value)


def test_an_inferred_hourly_span_with_a_far_range_start_advises_narrowing_not_binning():
    with pytest.raises(FillContinuousError) as excinfo:
        fill([{"_time": str(h * 3600), "host": "a"} for h in range(3)], ["host"],
             range_start=-1e12)
    assert str(excinfo.value).endswith(
        "span=1h from the gaps between rows, which needs more than %d time buckets from "
        "start=-1e12 to 7200 (1970-01-01 02:00:00 UTC). "
        "Give a wider span= or narrow the time range." % DEFAULT_MAX_BUCKETS), str(excinfo.value)


def test_an_inferred_hourly_span_over_the_row_limit_advises_a_wider_span():
    rows = [{"_time": str(h * 3600), "host": x} for h in range(24) for x in "abc"]
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"], max_rows=50)
    text = str(excinfo.value)
    assert text.startswith("fillcontinuous inferred span=1h from the rows;"), text
    assert text.endswith(
        "Give a wider span=, narrow the time range, or group by fewer fields."), text
    assert "bin _time" not in text, text


def test_an_inferred_span_just_under_an_hour_still_advises_binning():
    rows = [{"_time": str(h * 3599), "host": x} for h in range(24) for x in "abc"]
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"], max_rows=50)
    assert "bin _time span=1h" in str(excinfo.value), str(excinfo.value)


def test_rows_too_far_apart_to_measure_a_gap_are_refused_not_crashed():
    # -1.7e308 and 1.7e308 are finite, but their difference is inf: an infinite
    # inferred span made build_grid raise ValueError on inf / inf.
    rows = [{"_time": "-1.7e308", "host": "a"}, {"_time": "1.7e308", "host": "a"}]
    assert infer_span([-1.7e308, 1.7e308]) is None
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"])
    assert str(excinfo.value).startswith(
        "Cannot infer a span: the rows' times are too far apart to measure."), str(excinfo.value)
    assert str(excinfo.value).endswith("fillcontinuous span=1h by host")


@pytest.mark.parametrize("first,second", [
    ("0", "0.0000001"),
    # Either side of a microsecond step, so the two round to different buckets:
    # a grid of one time would add a row for each series here.
    ("1.0000004", "1.0000006"),
    # Over half a microsecond, which rounds to a whole one: read as span=1us, these
    # got a filled row for each series and advice to bin at 1us.
    ("0", "0.0000006"),
    ("0", "0.00000099"),
    ("-0.0000004", "0.0000004"),
    ("1767225600", "1767225600.0000007"),
])
def test_times_under_a_microsecond_apart_still_read_as_a_single_bucket(first, second):
    rows = [{"_time": first, "host": "a"}, {"_time": second, "host": "b"}]
    result = fill(rows, ["host"])
    assert result.records == rows
    assert result.filled_count == 0 and result.bucket_count == 1


@pytest.mark.parametrize("span", [1e300, 0.0004, 123456.789])
def test_the_inferred_row_message_is_under_256_with_the_largest_counts_and_the_advice_last(span):
    from fillcontinuous_core import too_many_rows_message
    text = too_many_rows_message(span, 10 ** 5, 10 ** 8, 10 ** 13, DEFAULT_MAX_ROWS, True)
    assert len(text) < 256, (len(text), text)
    assert text.endswith("or group by fewer fields."), text


def test_build_grid_tolerates_float_spans():
    grid = build_grid([0, 0.3], 0.1)
    assert len(grid) == 4
    assert grid[0] == 0
    assert grid[-1] == 0.3


# ---------------------------------------------------------------------------
# fill
# ---------------------------------------------------------------------------

def _record(moment, host, sourcetype, count):
    return {
        "_time": str(moment),
        "host": host,
        "sourcetype": sourcetype,
        "count": str(count),
    }


def test_fill_completes_every_series_in_every_bucket():
    records = [
        _record(100, "A", "x", 1),
        _record(100, "B", "y", 2),
        _record(300, "A", "x", 3),
    ]
    result = fill(records, ["host", "sourcetype"], span=100)

    assert result.bucket_count == 3          # 100, 200, 300
    assert result.series_count == 2          # (A,x) and (B,y)
    assert result.filled_count == 3          # (A,x)@200, (B,y)@200, (B,y)@300
    assert len(result.records) == 6          # 3 buckets x 2 series


def test_fill_preserves_original_rows_untouched():
    original = _record(100, "A", "x", 7)
    result = fill([original, _record(300, "A", "x", 9)], ["host"], span=100)

    survivors = [r for r in result.records if r["count"] == "7"]
    assert survivors == [{"_time": "100", "host": "A", "sourcetype": "x", "count": "7"}]


def test_fill_uses_the_fill_value_for_aggregate_fields():
    records = [_record(100, "A", "x", 1), _record(300, "A", "x", 3)]
    result = fill(records, ["host", "sourcetype"], span=100)

    gap = [r for r in result.records if r["_time"] == "200"][0]
    assert gap == {"_time": "200", "host": "A", "sourcetype": "x", "count": "0"}


def test_fill_honours_a_custom_fill_value():
    records = [_record(100, "A", "x", 1), _record(300, "A", "x", 3)]
    result = fill(records, ["host"], span=100, fillvalue="N/A")

    gap = [r for r in result.records if r["_time"] == "200"][0]
    assert gap["count"] == "N/A"


def test_fill_orders_output_by_time_then_series():
    records = [
        _record(300, "B", "y", 1),
        _record(100, "A", "x", 1),
    ]
    result = fill(records, ["host", "sourcetype"], span=100)

    seen = [(r["_time"], r["host"]) for r in result.records]
    assert seen == [
        ("100", "A"), ("100", "B"),
        ("200", "A"), ("200", "B"),
        ("300", "A"), ("300", "B"),
    ]


def test_fill_orders_group_values_as_text_like_stats():
    """`stats count by _time host` sorts the by values as text (observed on the dev Splunk:
    "9","10","2" come out 10, 2, 9), so numeric-looking values must not be ordered as numbers."""
    records = [_record(0, host, "x", 1) for host in ("9", "10", "2")]
    records.append(_record(7200, "9", "x", 1))
    result = fill(records, ["host"], span=3600)

    seen = [(r["_time"], r["host"]) for r in result.records]
    assert seen == [
        ("0", "10"), ("0", "2"), ("0", "9"),
        ("3600", "10"), ("3600", "2"), ("3600", "9"),
        ("7200", "10"), ("7200", "2"), ("7200", "9"),
    ]


def test_fill_orders_mixed_group_values_by_code_point_like_stats():
    """Observed stats order: digits, upper case, `_`, lower case, then non-ASCII."""
    hosts = ["Z", "_x", "a", "\u00e9", "-1", "10", "9", "z"]
    records = [_record(0, host, "x", 1) for host in hosts]
    records.append(_record(7200, "a", "x", 1))
    result = fill(records, ["host"], span=3600)

    expected = ["-1", "10", "9", "Z", "_x", "a", "z", "\u00e9"]
    for bucket in ("0", "3600", "7200"):
        assert [r["host"] for r in result.records if r["_time"] == bucket] == expected


def test_fill_orders_two_group_fields_one_after_the_other():
    """Field by field, like a tuple: (10,a) (2,10) (2,z): the first field decides, as text."""
    records = [_record(0, "2", "z", 1), _record(0, "10", "a", 1), _record(0, "2", "10", 1),
               _record(7200, "10", "a", 1)]
    result = fill(records, ["host", "sourcetype"], span=3600)

    for bucket in ("0", "3600", "7200"):
        assert [(r["host"], r["sourcetype"]) for r in result.records if r["_time"] == bucket] == [
            ("10", "a"), ("2", "10"), ("2", "z")]


def test_fill_marks_synthesised_rows_when_asked():
    records = [_record(100, "A", "x", 1), _record(300, "A", "x", 3)]
    result = fill(records, ["host"], span=100, marker_field="was_filled")

    by_time = {r["_time"]: r for r in result.records}
    assert by_time["100"]["was_filled"] == "0"
    assert by_time["200"]["was_filled"] == "1"
    assert by_time["300"]["was_filled"] == "0"


def test_fill_infers_the_span_when_it_is_omitted():
    records = [
        _record(0, "A", "x", 1),
        _record(100, "A", "x", 1),
        _record(400, "A", "x", 1),
    ]
    result = fill(records, ["host"])

    assert result.span == 100
    assert result.filled_count == 2          # 200 and 300


@pytest.mark.parametrize("window", [
    {"range_start": 0.0}, {"range_start": 50.0}, {"range_end": 500.0},
    {"range_start": 50.0, "range_end": 500.0},
])
def test_fill_refuses_to_guess_a_span_from_one_bucket(window):
    # A start= or end= asks for buckets beyond the data, which only a span can place.
    with pytest.raises(FillContinuousError) as excinfo:
        fill([_record(100, "A", "x", 1)], ["host"], **window)
    assert str(excinfo.value).startswith("Cannot infer a span from a single time bucket")


def test_one_bucket_without_a_span_comes_back_as_it_is():
    rows = [
        {"_time": "100", "host": "b", "bytes": "5", "_raw": "one", "_span": "300"},
        {"_time": "100", "host": "a", "bytes": "", "_raw": "two", "_span": "300"},
        {"_time": "100", "host": "a", "bytes": "7", "_raw": "three", "_span": "300"},
        {"host": "a", "note": "no timestamp"},
    ]
    given = [dict(row) for row in rows]
    result = fill(rows, ["host"])
    # Duplicates kept, in the command's order, the row without a time last.
    assert result.records == [given[1], given[2], given[0], given[3]]
    assert rows == given
    assert result.span is None
    assert (result.bucket_count, result.series_count) == (1, 2)
    assert (result.filled_count, result.skipped_count) == (0, 1)
    assert (result.off_grid_count, result.off_grid_pair) == (0, None)


def test_one_bucket_without_a_span_marks_every_timed_row_as_real():
    rows = [_record(100, "A", "x", 1), _record(100, "B", "x", 2), {"host": "A"}]
    result = fill(rows, ["host"], marker_field="was_filled")
    assert [row.get("was_filled") for row in result.records] == ["0", "0", None]
    assert "was_filled" not in result.records[2]


def test_a_lowered_maxrows_does_not_refuse_one_bucket_as_no_row_is_added():
    rows = [_record(100, "A", "x", 1), _record(100, "B", "x", 2)]
    assert fill(rows, ["host"], max_rows=1, max_buckets=1).records == rows


def test_one_row_at_the_far_end_of_time_comes_back():
    rows = [{"_time": "1.7e308", "host": "a"}]
    assert fill(rows, ["host"]).records == rows


@pytest.mark.parametrize("rows,keywords,words", [
    ([{"_time": "100", "host": "a", "was": "1"}], {"marker_field": "was"}, "already have"),
    ([{"_time": "100", "hots": "a"}], {}, "with a _time has that field"),
    ([{"_time": "-1.7e308", "host": "a"}, {"_time": "1.7e308", "host": "a"}], {},
     "too far apart to measure"),
])
def test_one_bucket_does_not_hide_a_mistake(rows, keywords, words):
    with pytest.raises(FillContinuousError) as excinfo:
        fill(rows, ["host"], **keywords)
    assert words in str(excinfo.value), str(excinfo.value)


@pytest.mark.parametrize("base", [0, 1, 1767225600, -1767225600])
def test_times_a_whole_microsecond_apart_are_still_two_buckets(base):
    # At today's dates floats step by 0.24 us, so 1us rows can read 0.95 us apart.
    # Every microsecond of a stretch is tried, as the error differs between them.
    for step in range(200):
        times = ["%d.%06d" % (base, step), "%d.%06d" % (base, step + 1)]
        result = fill([{"_time": times[0], "host": "a"}, {"_time": times[1], "host": "b"}],
                      ["host"])
        assert (result.span, result.bucket_count, result.filled_count) == (1e-6, 2, 2), times


def test_times_under_a_microsecond_apart_with_a_start_are_refused_as_one_bucket():
    with pytest.raises(FillContinuousError) as excinfo:
        fill([{"_time": "0", "host": "a"}, {"_time": "0.0000007", "host": "a"}], ["host"],
             range_start=-1.0)
    assert str(excinfo.value).startswith("Cannot infer a span from a single time bucket")


@pytest.mark.parametrize("all_time,ending", [
    (False, "give span= with start= or end=."),
    (True, "give span= with start= or end= in epoch seconds."),
])
def test_the_one_bucket_note_ends_with_the_advice_and_is_not_cut(all_time, ending):
    from fillcontinuous_core import one_bucket_note
    text = one_bucket_note(all_time)
    assert text.startswith("fillcontinuous added no rows: all rows with a numeric _time "
                           "are in one time bucket, so no span could be worked out.")
    assert text.endswith(ending), text
    assert len(text.encode("utf-8")) < 256, len(text)


def test_fill_passes_through_rows_without_a_usable_time():
    records = [
        _record(100, "A", "x", 1),
        _record(300, "A", "x", 3),
        {"host": "A", "note": "no timestamp"},
        {"_time": "not-a-number", "host": "A"},
    ]
    result = fill(records, ["host"], span=100)

    assert result.skipped_count == 2
    assert {"host": "A", "note": "no timestamp"} in result.records
    assert len(result.records) == 3 + 2      # 3 buckets, plus the 2 passed through


@pytest.mark.parametrize("span", [None, 86400])
@pytest.mark.parametrize("times", [
    ("2026_01_02", "2026_01_03", "2026_01_04"),      # strftime %Y_%m_%d
    ("12_30", "14_30", "16_30"),                     # strftime %H_%M
    ("1_767_225_600", "1_767_398_400", "1_767_484_800"),
    (" 2026_01_02 ", "2026_01_03", "2026_01_04"),
])
def test_fill_takes_a_time_holding_an_underscore_as_text(times, span):
    # float() reads 2026_01_02 as 20260102, a moment in August 1970; Splunk does not.
    records = [_record(when, host, "x", 1) for when, host in zip(times, ("A", "B", "A"))]

    result = fill(records, ["host"], span=span)

    assert (result.filled_count, result.skipped_count) == (0, 3)
    assert result.records == records


def test_one_underscore_date_among_epoch_rows_adds_nothing_of_its_own():
    day, first = 86400, 1767225600
    text = _record("2026_01_03", "A", "x", 9)

    result = fill([_record(first, "A", "x", 1), text, _record(first + 2 * day, "A", "x", 3)],
                  ["host"], span=day)

    # Counts first: read as a number, the date adds some 20,000 rows.
    assert (result.filled_count, result.skipped_count) == (1, 1)
    assert [row["_time"] for row in result.records] == [
        str(first), str(first + day), str(first + 2 * day), "2026_01_03"]
    assert result.records[-1] == text


@pytest.mark.parametrize("value", ["1767225600", "+10", " 10 ", "1e3", "20260102"])
def test_fill_still_takes_the_other_forms_of_a_number_as_a_time(value):
    result = fill([_record(value, "A", "x", 1)], ["host"], span=1)

    assert result.skipped_count == 0


def test_fill_returns_only_passthrough_when_nothing_is_timestamped():
    orphan = {"host": "A"}
    result = fill([orphan], ["host"], span=100)

    assert result.records == [orphan]
    assert result.bucket_count == 0
    assert result.filled_count == 0


def test_fill_keeps_an_absent_group_field_absent():
    records = [
        {"_time": "100", "host": "A", "count": "1"},
        {"_time": "300", "host": "A", "count": "3"},
        {"_time": "100", "host": "B", "sourcetype": "x", "count": "5"},
    ]
    result = fill(records, ["host", "sourcetype"], span=100)

    # The field is on one row, so it is a real group-by field; host A has no
    # value for it, and its filled row keeps that rather than inventing one.
    gap = [r for r in result.records if r["_time"] == "200" and r["host"] == "A"][0]
    assert "sourcetype" not in gap


def test_fill_treats_distinct_group_values_as_distinct_series():
    records = [
        _record(100, "A", "x", 1),
        _record(100, "A", "y", 1),
    ]
    result = fill(records, ["host", "sourcetype"], span=100)

    assert result.series_count == 2
    assert result.filled_count == 0          # one bucket, both series present


def _mv_record(moment, host, count=1, **extra):
    record = {
        "_time": moment if isinstance(moment, list) else str(moment),
        "host": host,
        "count": str(count),
    }
    record.update(extra)
    return record


def test_fill_treats_a_multivalue_group_value_as_one_series():
    # splunklib hands a multivalue field over as a list; the issue's two rows.
    records = [_mv_record(0, ["a", "b"]), _mv_record(7200, "a", 2)]
    result = fill(records, ["host"], span=3600)

    assert len(result.records) == 6
    assert result.series_count == 2
    assert result.filled_count == 4
    filled_mv = [
        r for r in result.records
        if r["host"] == ["a", "b"] and r["_time"] in ("3600", "7200")
    ]
    assert len(filled_mv) == 2
    assert all(isinstance(r["host"], list) for r in filled_mv)
    assert all(r["count"] == "0" for r in filled_mv)


def test_fill_keeps_the_multivalue_on_the_real_row():
    original = _mv_record(0, ["a", "b"])
    result = fill([original, _mv_record(7200, "a", 2)], ["host"], span=3600)

    real = [r for r in result.records if r["_time"] == "0" and r["count"] == "1"]
    assert len(real) == 1
    assert real[0]["host"] == ["a", "b"]


def test_fill_keys_a_multivalue_on_its_values_in_order():
    result = fill([_mv_record(0, ["a", "b"]), _mv_record(0, ["b", "a"])], ["host"], span=3600)
    assert result.series_count == 2

    # A one-item list is the same series as the plain string it stands for.
    result = fill([_mv_record(0, ["a"]), _mv_record(3600, "a")], ["host"], span=3600)
    assert result.series_count == 1
    assert result.filled_count == 0


def test_fill_orders_a_multivalue_series_by_its_joined_values():
    records = [
        _mv_record(0, "b"),
        _mv_record(0, ["a", "b"]),
        _mv_record(0, "a"),
        _mv_record(3600, "a"),
    ]
    result = fill(records, ["host"], span=3600)

    first_bucket = [r["host"] for r in result.records if r["_time"] == "0"]
    assert first_bucket == ["a", ["a", "b"], "b"]


def test_fill_multivalue_with_a_second_group_field():
    records = [
        {"_time": "0", "host": ["a", "b"], "sourcetype": "x", "count": "1"},
        {"_time": "0", "host": ["a", "b"], "sourcetype": "y", "count": "1"},
        {"_time": "7200", "host": ["a", "b"], "sourcetype": "x", "count": "1"},
    ]
    result = fill(records, ["host", "sourcetype"], span=3600)

    assert result.series_count == 2
    assert result.filled_count == 3
    gap = [r for r in result.records if r["_time"] == "3600" and r["sourcetype"] == "y"]
    assert len(gap) == 1 and gap[0]["host"] == ["a", "b"]


def test_fill_does_not_copy_a_large_multivalue_into_every_filled_row():
    # Two rows of a 1000-value multivalue, 5000 buckets apart. Copying the list
    # and its joined sort string per filled row took about 90 MB here; one copy
    # per series stays near 2 MB.
    import tracemalloc

    big = ["value%04d" % i for i in range(1000)]
    records = [_mv_record(0, big), _mv_record(3600 * 5000, big)]
    tracemalloc.start()
    try:
        result = fill(records, ["host"], span=3600)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert result.filled_count == 4999
    assert all(r["host"] == big for r in result.records)
    assert peak < 20 * 2 ** 20, "peak %d bytes" % peak


def test_fill_passes_through_a_multivalue_time():
    # Not a new failure path (a list is not a numeric time); it pins the
    # warning route for a multivalue _time next to the group-by change.
    records = [_mv_record(0, "a"), _mv_record(7200, "a"), _mv_record(["100", "200"], "a")]
    result = fill(records, ["host"], span=3600)

    assert result.skipped_count == 1
    assert any(r["_time"] == ["100", "200"] for r in result.records)


def test_fill_sets_span_on_synthesised_rows_when_the_input_carries_it():
    records = [
        {"_time": "100", "_span": "100", "host": "A", "count": "1"},
        {"_time": "300", "_span": "100", "host": "A", "count": "3"},
    ]
    result = fill(records, ["host"], span=100)

    gap = [r for r in result.records if r["_time"] == "200"][0]
    assert gap["_span"] == "100"


def test_fill_omits_other_internal_fields_from_synthesised_rows():
    records = [
        {"_time": "100", "_raw": "something", "host": "A", "count": "1"},
        {"_time": "300", "_raw": "something", "host": "A", "count": "3"},
    ]
    result = fill(records, ["host"], span=100)

    gap = [r for r in result.records if r["_time"] == "200"][0]
    assert "_raw" not in gap


def test_fill_keeps_duplicate_rows_rather_than_dropping_them():
    duplicate = _record(100, "A", "x", 1)
    result = fill([duplicate, dict(duplicate)], ["host"], span=100)

    assert len([r for r in result.records if r["_time"] == "100"]) == 2


def test_fill_collects_value_fields_from_every_row():
    # The second row introduces a field the first does not have; a synthesised
    # row must still carry it, or the result set has ragged columns.
    records = [
        {"_time": "100", "host": "A", "count": "1"},
        {"_time": "300", "host": "A", "count": "3", "bytes": "512"},
    ]
    result = fill(records, ["host"], span=100)

    gap = [r for r in result.records if r["_time"] == "200"][0]
    assert gap["count"] == "0"
    assert gap["bytes"] == "0"


def test_fill_does_not_give_a_real_row_a_field_it_lacks():
    # The README and listing say only added rows get the fill value for a field
    # that some rows lack: a real row is passed on as it came.
    records = [
        {"_time": "100", "host": "A", "count": "1"},
        {"_time": "300", "host": "A", "count": "3", "bytes": "512"},
    ]
    result = fill(records, ["host"], span=100)

    first = [r for r in result.records if r["_time"] == "100"][0]
    assert first == {"_time": "100", "host": "A", "count": "1"}


def test_fill_extends_to_an_explicit_range():
    records = [_record(200, "A", "x", 1)]
    result = fill(records, ["host"], span=100, range_start=0, range_end=400)

    times = sorted({r["_time"] for r in result.records}, key=float)
    assert times == ["0", "100", "200", "300"]


def test_fill_respects_the_bucket_ceiling():
    records = [_record(0, "A", "x", 1), _record(1000000, "A", "x", 1)]
    with pytest.raises(FillContinuousError):
        fill(records, ["host"], span=1, max_buckets=1000)


def test_fill_at_the_default_limit_does_not_suggest_raising_maxbuckets():
    with pytest.raises(FillContinuousError) as excinfo:
        fill([_record(0, "a", "x", 1)], ["host"], span=60, range_end=60 * 200000)
    message = str(excinfo.value)
    assert "maxbuckets" not in message
    assert "%d time buckets" % DEFAULT_MAX_BUCKETS in message
    assert "Widen the span" in message


def test_fill_default_bucket_ceiling_is_exposed():
    assert DEFAULT_MAX_BUCKETS > 0


def test_fill_treats_none_options_as_defaults():
    # An unset search-command option arrives as None rather than being omitted,
    # and must not blow up with a bare TypeError deep in the grid builder.
    records = [_record(100, "A", "x", 1), _record(300, "A", "x", 3)]
    result = fill(records, ["host"], span=100, fillvalue=None, max_buckets=None)

    gap = [r for r in result.records if r["_time"] == "200"][0]
    assert gap["count"] == "0"


def test_build_grid_treats_none_max_buckets_as_the_default():
    assert build_grid([0, 300], 100, max_buckets=None) == [0, 100, 200, 300]


# ---------------------------------------------------------------------------
# resource limits
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "1e400", "Infinity"])
def test_fill_rejects_non_finite_timestamps(value):
    # An infinite timestamp makes the gap to the next bucket infinite, so the
    # grid builder spins until the bucket guard trips; nan compares false
    # against everything and would become a bucket of its own. Both are treated
    # as unparseable, so the row passes through rather than being dropped.
    records = [
        _record(100, "A", "x", 1),
        _record(200, "A", "x", 2),
        {"_time": value, "host": "A", "sourcetype": "x", "count": "9"},
    ]
    result = fill(records, ["host"], span=100)

    assert result.skipped_count == 1
    assert result.bucket_count == 2


def test_fill_caps_the_row_product_not_just_the_bucket_count():
    # 400 series over 201 buckets is 80400 rows from 401 inputs. The grid alone
    # is far inside its limit, so bounding buckets does not bound the output.
    records = [
        {"_time": "0", "host": "h%d" % index, "count": "1"} for index in range(400)
    ]
    records.append({"_time": str(200 * 3600), "host": "h0", "count": "1"})

    with pytest.raises(FillContinuousError) as excinfo:
        fill(records, ["host"], span=3600.0, max_rows=10000)

    message = str(excinfo.value)
    assert "80400 rows" in message
    assert "400 series" in message


def test_fill_allows_a_product_within_the_row_limit():
    records = [
        {"_time": "0", "host": "h%d" % index, "count": "1"} for index in range(4)
    ]
    records.append({"_time": "300", "host": "h0", "count": "1"})

    result = fill(records, ["host"], span=100.0, max_rows=1000)
    assert len(result.records) == 4 * 4      # 4 buckets x 4 series


def test_fill_treats_none_max_rows_as_the_default():
    records = [_record(100, "A", "x", 1), _record(300, "A", "x", 3)]
    assert fill(records, ["host"], span=100, max_rows=None).bucket_count == 3


# ---------------------------------------------------------------------------
# field_names
# ---------------------------------------------------------------------------

def test_field_names_is_the_ordered_union_without_duplicates():
    records = [{"b": 1, "a": 2}, {"a": 3, "c": 4}, {"d": 5, "b": 6}]
    assert field_names(records) == ["b", "a", "c", "d"]


def test_field_names_of_nothing_is_empty():
    assert field_names([]) == []


def test_field_names_sees_internal_fields_that_only_a_later_real_row_has():
    # A synthesised row sorts first and omits _raw and _extra; the real row
    # after it carries them. The union must include both.
    records = [
        {"_time": "0", "host": "a", "count": "5"},
        {"_time": "3600", "host": "a", "count": "1", "_raw": "r", "_extra": "x"},
    ]
    result = fill(records, ["host"], span=HOUR)
    assert result.records[0].get("_raw") is None
    names = field_names(result.records)
    assert "_raw" in names and "_extra" in names
    assert len(names) == len(set(names))


def test_field_names_includes_a_field_only_a_passthrough_row_carries():
    records = [
        {"_time": "0", "host": "a", "count": "1"},
        {"_time": "7200", "host": "a", "count": "2"},
        {"host": "a", "count": "3", "only_here": "y"},      # no _time
    ]
    result = fill(records, ["host"], span=HOUR)
    assert result.skipped_count == 1
    assert "only_here" in field_names(result.records)


# ---------------------------------------------------------------------------
# non-finite start and end
# ---------------------------------------------------------------------------

_NON_FINITE = [float("inf"), float("-inf"), float("nan")]


@pytest.mark.parametrize("option", ["range_start", "range_end"])
@pytest.mark.parametrize("value", _NON_FINITE)
def test_build_grid_rejects_a_non_finite_range_bound(option, value):
    # -inf used to escape as an OverflowError from int(); nan and +inf start
    # were silently ignored because every comparison with them is false.
    with pytest.raises(FillContinuousError) as excinfo:
        build_grid([0, 100], 100, **{option: value})
    name = option.replace("range_", "")
    assert "%s=" % name in str(excinfo.value)
    assert "finite" in str(excinfo.value)


@pytest.mark.parametrize("option", ["range_start", "range_end"])
@pytest.mark.parametrize("value", _NON_FINITE)
def test_fill_rejects_a_non_finite_range_bound(option, value):
    with pytest.raises(FillContinuousError) as excinfo:
        fill([_record(0, "A", "x", 1)], ["host"], span=100, **{option: value})
    name = option.replace("range_", "")
    assert "%s=" % name in str(excinfo.value)
    assert "finite" in str(excinfo.value)


def test_fill_rejects_a_non_finite_range_bound_when_no_row_has_a_time():
    # The answer must not depend on whether any row had a usable _time.
    with pytest.raises(FillContinuousError):
        fill([{"host": "a"}], ["host"], range_start=float("nan"))


def test_build_grid_reports_an_unreachable_range_start_as_the_bucket_limit():
    # A finite start so far back that (first - start) / span overflows to inf
    # before int() sees it.
    with pytest.raises(FillContinuousError) as excinfo:
        build_grid([0], 0.001, range_start=-1.7e308)
    assert "time buckets" in str(excinfo.value)


def test_fill_reports_an_unreachable_range_start_as_the_bucket_limit():
    with pytest.raises(FillContinuousError) as excinfo:
        fill([_record(0, "A", "x", 1)], ["host"], span=0.001, range_start=-1.7e308)
    assert "time buckets" in str(excinfo.value)


@pytest.mark.parametrize("value", [None, 0, 1767225600.5, -1.7e308])
def test_check_range_bound_accepts_none_and_finite_values(value):
    assert check_range_bound("start", value) == value


# ---------------------------------------------------------------------------
# marker= must name a new field (item 248)
# ---------------------------------------------------------------------------

def test_a_marker_naming_a_group_by_field_is_refused():
    records = [_record(0, "a", "x", 1), _record(7200, "b", "x", 2)]
    with pytest.raises(FillContinuousError) as raised:
        fill(records, ["host"], span=3600, marker_field="host")
    assert "marker=host" in str(raised.value)
    assert "group-by" in str(raised.value)


@pytest.mark.parametrize("name", ["_time", "_span", "__mv_host"])
def test_a_marker_the_command_or_sdk_uses_itself_is_refused(name):
    records = [_record(0, "a", "x", 1), _record(7200, "b", "x", 2)]
    with pytest.raises(FillContinuousError) as raised:
        fill(records, ["host"], span=3600, marker_field=name)
    assert "marker=" + name in str(raised.value)


def test_a_marker_naming_an_aggregate_is_refused_and_nothing_is_overwritten():
    records = [_record(0, "a", "x", 1), _record(7200, "b", "x", 2)]
    with pytest.raises(FillContinuousError) as raised:
        fill(records, ["host"], span=3600, marker_field="count")
    assert "marker=count" in str(raised.value)
    assert "already have" in str(raised.value)
    assert records[0]["count"] == "1"


@pytest.mark.parametrize("extra", [
    {"was_filled": "kept"},
    {"was_filled": ""},
])
def test_a_marker_present_on_only_one_row_is_still_refused(extra):
    records = [_record(0, "a", "x", 1), dict(_record(7200, "a", "x", 2), **extra)]
    with pytest.raises(FillContinuousError) as raised:
        fill(records, ["host"], span=3600, marker_field="was_filled")
    assert "already have" in str(raised.value)


def test_a_marker_present_only_on_a_row_without_a_time_is_still_refused():
    records = [_record(0, "a", "x", 1), {"host": "a", "was_filled": "y"}]
    with pytest.raises(FillContinuousError):
        fill(records, ["host"], span=3600, marker_field="was_filled")


def test_a_marker_that_differs_only_in_case_is_a_new_field():
    records = [_record(0, "a", "x", 1), _record(7200, "a", "x", 2)]
    result = fill(records, ["host"], span=3600, marker_field="Host")
    assert {r["Host"] for r in result.records} == {"0", "1"}


def test_group_fields_given_as_an_iterator_are_not_used_up_by_the_marker_check():
    records = [_record(0, "a", "x", 1), _record(7200, "b", "x", 2)]
    result = fill(records, iter(["host"]), span=3600, marker_field="was_filled")
    assert result.series_count == 2
    assert len(result.records) == 6


def test_a_marker_with_no_results_is_not_an_error():
    assert fill([], ["host"], span=3600, marker_field="was_filled").records == []


def test_check_marker_returns_accepted_names():
    assert check_marker(None, ["host"]) is None
    assert check_marker("", ["host"]) == ""
    assert check_marker("was_filled", ["host"]) == "was_filled"
    assert check_marker("_filled", ["host"]) == "_filled"
    assert check_marker("Host", ["host"]) == "Host"


def test_check_marker_refuses_time_before_group_fields():
    with pytest.raises(FillContinuousError) as raised:
        check_marker("_time", ["_time"])
    assert "sets itself" in str(raised.value)


# ---------------------------------------------------------------------------
# Day and week buckets on the user's local midnight (item 250)
# ---------------------------------------------------------------------------

def _zone_offset(name):
    """utc_offset function from the host's tz database (skips where it has none)."""
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        zone = zoneinfo.ZoneInfo(name)
    except Exception:                       # no tz data on this host
        pytest.skip("no tz database for %s" % name)
    from datetime import datetime, timezone

    def offset(moment):
        return int(datetime.fromtimestamp(moment, zone).utcoffset().total_seconds())
    return offset


# Local midnights of Europe/London around the 2026 changes (as Splunk binned them).
LONDON = {
    ("oct", 22): 1792623600, ("oct", 23): 1792710000, ("oct", 24): 1792796400,
    ("oct", 25): 1792882800, ("oct", 26): 1792972800, ("oct", 27): 1793059200,
    ("oct", 28): 1793145600,
    ("mar", 27): 1774569600, ("mar", 28): 1774656000, ("mar", 29): 1774742400,
    ("mar", 30): 1774825200, ("mar", 31): 1774911600,
}


def _all_midnight(grid, offset):
    return [(moment + offset(moment)) % 86400 for moment in grid]


def test_whole_day_end_extension_stays_on_local_midnight_across_the_change():
    london = _zone_offset("Europe/London")
    real = [LONDON[("oct", 23)], LONDON[("oct", 24)]]
    grid = build_grid(real, DAY, range_end=LONDON[("oct", 28)], utc_offset=london)
    # 28 Oct 00:00 is the end, so it is not a bucket of the window.
    assert grid == [LONDON[("oct", d)] for d in (23, 24, 25, 26, 27)]
    # Without the zone the fixed 86400 s steps drift to 23:00 after the change.
    drift = build_grid(real, DAY, range_end=LONDON[("oct", 28)])
    assert drift[-3:] == [1792969200, 1793055600, 1793142000]


def test_whole_day_start_extension_stays_on_local_midnight_across_the_change():
    london = _zone_offset("Europe/London")
    real = [LONDON[("mar", 30)], LONDON[("mar", 31)]]
    grid = build_grid(real, DAY, range_start=LONDON[("mar", 27)], utc_offset=london)
    assert grid == [LONDON[("mar", d)] for d in (27, 28, 29, 30, 31)]
    assert build_grid(real, DAY, range_start=LONDON[("mar", 27)])[:2] == [1774566000, 1774652400]


def test_whole_day_interior_run_across_the_change_is_five_local_midnights():
    london = _zone_offset("Europe/London")
    real = [LONDON[("oct", 22)], LONDON[("oct", 28)]]
    grid = build_grid(real, DAY, utc_offset=london)
    assert grid == [LONDON[("oct", d)] for d in (22, 23, 24, 25, 26, 27, 28)]
    assert all(value == 0 for value in _all_midnight(grid, london))


def test_whole_day_25_hour_day_adds_no_row():
    london = _zone_offset("Europe/London")
    assert build_grid([LONDON[("oct", 25)], LONDON[("oct", 26)]], DAY,
                      utc_offset=london) == [LONDON[("oct", 25)], LONDON[("oct", 26)]]
    # The 23-hour day too.
    assert build_grid([LONDON[("mar", 29)], LONDON[("mar", 30)]], DAY,
                      utc_offset=london) == [LONDON[("mar", 29)], LONDON[("mar", 30)]]


def test_whole_week_buckets_keep_local_weekday_and_midnight():
    zoneinfo = pytest.importorskip("zoneinfo")
    from datetime import datetime
    london = _zone_offset("Europe/London")
    zone = zoneinfo.ZoneInfo("Europe/London")
    # Mondays 00:00 local: 19 and 26 Oct (the clocks go back on 25 Oct), 2 and 9 Nov.
    mondays = [int(datetime(2026, month, day, tzinfo=zone).timestamp())
               for month, day in ((10, 19), (10, 26), (11, 2), (11, 9))]
    assert build_grid([mondays[0], mondays[3]], WEEK, utc_offset=london) == mondays
    assert build_grid([mondays[0]], WEEK, range_end=mondays[3], utc_offset=london) == mondays[:3]
    assert build_grid([mondays[0]], WEEK, range_end=mondays[3] + 1, utc_offset=london) == mondays
    assert build_grid([mondays[3]], WEEK, range_start=mondays[0], utc_offset=london) == mondays


def test_whole_day_grid_ignores_the_zone_for_sub_day_and_non_day_spans():
    london = _zone_offset("Europe/London")
    for span in (HOUR, 12 * HOUR, 36 * HOUR):
        args = ([LONDON[("oct", 23)], LONDON[("oct", 28)]], span)
        assert build_grid(*args, utc_offset=london) == build_grid(*args)


def test_a_utc_offset_of_zero_changes_nothing():
    real = [0, 4 * DAY]
    assert build_grid(real, DAY, range_end=7 * DAY, utc_offset=lambda m: 0) == \
        build_grid(real, DAY, range_end=7 * DAY)


def test_an_offset_function_that_cannot_answer_falls_back_to_the_fixed_rules():
    real = [0, 4 * DAY + HOUR]
    assert build_grid(real, DAY, range_end=6 * DAY, utc_offset=lambda m: None) == \
        build_grid(real, DAY, range_end=6 * DAY)


def _santiago_like(moment):
    """A zone whose clocks go forward at local midnight on day 3 (epoch 3 * 86400 - 0)."""
    # Offset 0 before epoch 3 * DAY, +1h from then on: local 00:00 of day 3 does not exist
    # (the wall clock jumps from 24:00 to 01:00).
    return 0 if moment < 3 * DAY else 3600


def test_a_zone_that_changes_at_midnight_gets_one_bucket_per_local_day():
    grid = build_grid([0, 6 * DAY - 3600], DAY, utc_offset=_santiago_like)
    assert grid == sorted(set(grid))
    # Day 3's midnight does not exist, so its bucket is the first moment after the change.
    assert grid == [0, DAY, 2 * DAY, 3 * DAY, 4 * DAY - 3600, 5 * DAY - 3600, 6 * DAY - 3600]
    ext = build_grid([0], DAY, range_end=5 * DAY, utc_offset=_santiago_like)
    assert ext == sorted(set(ext))
    assert len(ext) == 6


def test_a_zone_that_falls_back_at_midnight_uses_the_second_midnight():
    def havana(moment):
        return 3600 if moment < 3 * DAY else 0
    # Local 00:00 of day 3 happens twice, at 3 * DAY - 3600 and at 3 * DAY; bin
    # labels the day with the second (seen for the Azores, October 2026).
    grid = build_grid([-3600], DAY, range_end=5 * DAY, utc_offset=havana)
    assert grid == [-3600, DAY - 3600, 2 * DAY - 3600, 3 * DAY, 4 * DAY]


def test_a_repeated_wall_time_other_than_midnight_keeps_its_first_occurrence():
    london = _zone_offset("Europe/London")
    # Rows at 01:00 local. 01:00 of 25 October happens twice; only a midnight
    # takes the second.
    real = [LONDON[("oct", 24)] + HOUR, LONDON[("oct", 26)] + HOUR]
    grid = build_grid(real, DAY, utc_offset=london)
    assert grid == [real[0], LONDON[("oct", 25)] + HOUR, real[1]]


def test_a_far_start_with_a_zone_still_trips_the_bucket_limit_lazily():
    london = _zone_offset("Europe/London")
    with pytest.raises(FillContinuousError, match="more than"):
        build_grid([LONDON[("oct", 24)]], DAY, range_start=-1e12, utc_offset=london)
    with pytest.raises(FillContinuousError, match="more than"):
        build_grid([LONDON[("oct", 24)]], DAY, range_start=0, max_buckets=1000,
                   utc_offset=london)


def test_range_start_on_a_filled_local_midnight_is_included_and_one_second_later_still_holds_that_day():
    london = _zone_offset("Europe/London")
    real = [LONDON[("mar", 30)]]
    on = build_grid(real, DAY, range_start=LONDON[("mar", 28)], utc_offset=london)
    assert on == [LONDON[("mar", 28)], LONDON[("mar", 29)], LONDON[("mar", 30)]]
    after = build_grid(real, DAY, range_start=LONDON[("mar", 28)] + 1, utc_offset=london)
    # The day that holds 00:00:01 is the 28th: timechart span=1d shows it too.
    assert after == on


def test_range_end_is_never_exceeded():
    london = _zone_offset("Europe/London")
    grid = build_grid([LONDON[("oct", 24)]], DAY, range_end=LONDON[("oct", 27)] - 1, utc_offset=london)
    assert grid[-1] == LONDON[("oct", 26)]


def test_fill_places_the_filled_rows_on_local_midnight():
    london = _zone_offset("Europe/London")
    rows = [{"_time": str(LONDON[("oct", d)]), "host": h, "count": "1"}
            for d, h in ((23, "a"), (24, "a"), (24, "b"))]
    result = fill(rows, ["host"], span=DAY, range_end=LONDON[("oct", 27)] + 1, utc_offset=london)
    by_host = {}
    for row in result.records:
        by_host.setdefault(row["host"], []).append(int(row["_time"]))
    expected = [LONDON[("oct", d)] for d in (23, 24, 25, 26, 27)]
    assert by_host["a"] == expected
    assert by_host["b"] == expected
    real = [row for row in result.records if row["count"] == "1"]
    assert len(real) == 3


# ---------------------------------------------------------------------------
# parse_splunk_tz
# ---------------------------------------------------------------------------

def _captured_tz(name):
    """A `_tz` string captured from Splunk 10.6.1 on 2026-12-17 as a user with that tz.

    London, Sydney and New York were users with tz=Europe/London, Australia/Sydney
    and America/New_York on a UTC server; utc was the admin user (tz unset).
    kolkata, sao_paulo, havana and asuncion were captured on 2026-12-27 from
    searches run with tz= set to that zone.
    """
    import json
    import os
    path = os.path.join(os.path.dirname(__file__), "data", "fillcontinuous_tz.json")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)[name]


def test_parse_splunk_tz_reads_the_utc_string():
    offset = parse_splunk_tz(_captured_tz("utc"))
    assert [offset(0), offset(1792972800), offset(4102444800)] == [0, 0, 0]


def test_parse_splunk_tz_reads_london_on_both_sides_of_both_changes():
    offset = parse_splunk_tz(_captured_tz("london"))
    assert offset(1792796400) == 3600      # 24 Oct 2026 00:00 +0100
    assert offset(1792972800) == 0         # 26 Oct 00:00 +0000
    assert offset(1792890000 - 1) == 3600  # the second before the clocks go back
    assert offset(1792890000) == 0
    assert offset(1774569600) == 0         # 27 Mar 2026
    assert offset(1774825200) == 3600      # 30 Mar 00:00 +0100
    assert offset(1910000000) == 3600      # July 2030, well past 2026: BST
    assert offset(1921000000) == 0         # November 2030: GMT


def test_parse_splunk_tz_reads_the_southern_hemisphere():
    offset = parse_splunk_tz(_captured_tz("sydney"))
    assert offset(1767225600) == 39600     # 1 Jan 2026: summer time, +11
    assert offset(1782864000) == 36000     # 1 Jul 2026: +10


def test_parse_splunk_tz_agrees_with_the_tz_database_for_every_captured_zone():
    zoneinfo = pytest.importorskip("zoneinfo")
    from datetime import datetime
    for key, name in (("london", "Europe/London"), ("sydney", "Australia/Sydney"),
                      ("new_york", "America/New_York")):
        try:
            zone = zoneinfo.ZoneInfo(name)
        except Exception:
            pytest.skip("no tz database")
        offset = parse_splunk_tz(_captured_tz(key))
        for moment in range(1500000000, 2000000000, 86400 * 7 + 3333):
            assert offset(moment) == int(datetime.fromtimestamp(moment, zone).utcoffset().total_seconds()), (key, moment)


def test_parse_splunk_tz_gives_no_answer_outside_the_listed_transitions():
    offset = parse_splunk_tz(_captured_tz("london"))
    assert offset(-1e12) is None
    assert offset(4102444800) is None      # 2100, past the last listed transition
    assert offset(float("nan")) is None
    assert offset(float("inf")) is None
    assert offset(None) is None


_VALID = "### SERIALIZED TIMEZONE FORMAT 1.0;Y3600 YS 42 53 54;Y0 NW 47 4D 54;@100 1;@200 0;@300 1;F;$"


def test_parse_splunk_tz_accepts_a_small_hand_written_string():
    offset = parse_splunk_tz(_VALID)
    assert [offset(150), offset(250), offset(100), offset(99), offset(300)] == [0, 3600, 0, None, None]


@pytest.mark.parametrize("text", [
    None,
    "",
    b"### SERIALIZED TIMEZONE FORMAT 1.0;C0;Y0 NW 55 54 43;$",
    "### SERIALIZED TIMEZONE FORMAT 2.0;C0;Y0 NW 55 54 43;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;",
    "### SERIALIZED TIMEZONE FORMAT 1.0;C0;Y0 NW 55 54 43",             # no terminator
    "### SERIALIZED TIMEZONE FORMAT 1.0;C0;Y0 NW 55 54 43;$ extra",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Yabc NW 55;$",                  # offset not a number
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y1.5 NW 55;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y1e3 NW 55;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y1000000000 NW 55;$",           # absurd offset
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 nw 55;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW ZZ;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;Y0 NW 55;$",            # two types, no transitions
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@100 1;@200 0;$",       # type out of range
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@100 -1;@200 0;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@200 0;@100 0;$",       # decreasing
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@100 0;@100 0;$",       # repeated
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@100;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@100 0 0;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;@100 0;Y0 NW 55;$",              # transition before its type
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@100 0;Y0 NW 55;$",     # type after a transition
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@100 0;F;F;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;F;@100 0;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@100 0;Q1;$",           # unknown record
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;;@100 0;$",             # empty record
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;@" + "9" * 400 + " 0;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y" + "9" * 5000 + " NW 55;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;C0;Y0 NW 55;@100 0;$",           # C only with no transitions
    "### SERIALIZED TIMEZONE FORMAT 1.0;C0;C0;Y0 NW 55;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Cx;Y0 NW 55;$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55 " + "AB " * 50 + ";$",
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y\u0663 NW 55;$",                # non-ASCII digit
    "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;$" + "x" * (1024 * 1024),
    _VALID.replace(";F;$", ";F;$\n"),
    12345,
    ["### SERIALIZED TIMEZONE FORMAT 1.0;C0;Y0 NW 55 54 43;$"],
])
def test_parse_splunk_tz_refuses_anything_it_does_not_fully_understand(text):
    assert parse_splunk_tz(text) is None


def test_parse_splunk_tz_refuses_too_many_types_and_transitions():
    types = ";".join("Y0 NW 55" for _ in range(300))
    assert parse_splunk_tz("### SERIALIZED TIMEZONE FORMAT 1.0;%s;@1 0;$" % types) is None
    many = ";".join("@%d 0" % i for i in range(6000))
    assert parse_splunk_tz("### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;%s;$" % many) is None


def test_parse_splunk_tz_is_quick_on_the_longest_accepted_string():
    import time
    many = ";".join("@%d 0" % i for i in range(4000))
    text = "### SERIALIZED TIMEZONE FORMAT 1.0;Y0 NW 55;%s;F;$" % many
    start = time.process_time()    # not the clock: a busy host is not a slow parser
    assert parse_splunk_tz(text) is not None
    assert time.process_time() - start < 1.0


def test_a_zone_that_runs_out_part_way_redoes_that_stretch_in_fixed_seconds():
    def runs_out(moment):
        return 0 if moment < 3 * DAY else None
    real = [0, 2 * DAY]
    # end= reaches into the part the zone does not cover: the whole extension is
    # the fixed-seconds one, and the interior (inside the covered part) is unchanged.
    assert build_grid(real, DAY, range_end=6 * DAY, utc_offset=runs_out) == \
        build_grid(real, DAY, range_end=6 * DAY)


def test_an_offset_function_that_raises_never_fails_the_grid():
    def broken(moment):
        raise OverflowError("out of range")
    real = [0, 4 * DAY + HOUR]
    assert build_grid(real, DAY, range_end=6 * DAY, range_start=-2 * DAY, utc_offset=broken) == \
        build_grid(real, DAY, range_end=6 * DAY, range_start=-2 * DAY)


# Midnights of UTC around London's clocks going back on 25 Oct 2026: rows binned by a
# search in UTC (a summary index, say), then read by a London user.
UTC_OCT = {d: 1792454400 + (d - 20) * 86400 for d in range(18, 31)}


def test_rows_binned_in_utc_days_keep_fixed_steps_for_a_london_user():
    london = parse_splunk_tz(_captured_tz("london"))
    # A gap across the change: in local time 10 days less an hour, so the rows do
    # not follow London's days. Local stepping would put the 26th to 29th at 01:00 UTC.
    grid = build_grid([UTC_OCT[20], UTC_OCT[30]], DAY, utc_offset=london)
    assert grid == [UTC_OCT[d] for d in range(20, 31)]
    # Rows on both sides of the change say the same for the end= extension.
    grid = build_grid([UTC_OCT[23], UTC_OCT[26]], DAY, range_start=UTC_OCT[20],
                      range_end=UTC_OCT[29], utc_offset=london)
    assert grid == [UTC_OCT[d] for d in range(20, 29)]


def test_rows_on_london_midnight_on_both_sides_of_the_change_are_still_stepped_locally():
    london = parse_splunk_tz(_captured_tz("london"))
    real = [LONDON[("oct", 23)], LONDON[("oct", 26)]]
    grid = build_grid(real, DAY, range_end=LONDON[("oct", 28)], utc_offset=london)
    assert grid == [LONDON[("oct", d)] for d in range(23, 28)]


# ---------------------------------------------------------------------------
# A span left out is worked out in days across a clock change (item 377)
# ---------------------------------------------------------------------------

# More London local midnights, around the clocks going forward on 29 Mar 2026.
LONDON_SPRING = {
    ("mar", 16): 1773619200, ("mar", 23): 1774224000, ("apr", 6): 1775430000,
    ("apr", 13): 1776034800, ("apr", 20): 1776639600,
}
# 29 Oct 2026, 00:00 in London.
LONDON_OCT_29 = 1793232000


def _day_rows(times):
    return [{"_time": str(moment), "host": "a", "count": "1"} for moment in times]


def _filled(result):
    # float first: rows written 1774569600.0 give added rows written the same way.
    return [int(float(r["_time"])) for r in result.records if r["count"] == "0"]


@pytest.mark.parametrize("times,span,filled", [
    # The 23-hour day: no 28 March 23:00.
    ([LONDON[("mar", 28)], LONDON[("mar", 29)], LONDON[("mar", 30)]], DAY, []),
    # The 25-hour day is the only one-day gap beside a three-day one.
    ([LONDON[("oct", 25)], LONDON[("oct", 26)], LONDON_OCT_29], DAY,
     [LONDON[("oct", 27)], LONDON[("oct", 28)]]),
    # Weekly rows: the week of the change is an hour short.
    ([LONDON_SPRING[("mar", 16)], LONDON_SPRING[("mar", 23)], LONDON[("mar", 30)],
      LONDON_SPRING[("apr", 20)]], WEEK,
     [LONDON_SPRING[("apr", 6)], LONDON_SPRING[("apr", 13)]]),
], ids=["spring-days", "autumn-days", "weeks"])
def test_a_left_out_span_is_counted_in_local_days_across_a_clock_change(times, span, filled):
    london = parse_splunk_tz(_captured_tz("london"))
    result = fill(_day_rows(times), ["host"], utc_offset=london)
    assert result.span == span
    assert _filled(result) == filled
    assert result.off_grid_count == 0
    assert result == fill(_day_rows(times), ["host"], span=span, utc_offset=london)


@pytest.mark.parametrize("days", [(23, 24, 25), (24, 25)])
def test_a_midnight_the_clocks_skip_is_still_one_day(days):
    """Cairo goes forward at midnight, so bin labels 24 April at 01:00.

    24 to 25 April is then 23 hours, in seconds and on the wall clock alike.
    """
    cairo = _zone_offset("Africa/Cairo")
    midnights = {23: 1776895200, 24: 1776981600, 25: 1777064400}
    result = fill(_day_rows(midnights[d] for d in days), ["host"], utc_offset=cairo)
    assert result.span == DAY
    assert _filled(result) == []
    assert result.off_grid_count == 0


def test_a_given_day_span_gets_no_off_grid_count_after_a_skipped_midnight():
    cairo = _zone_offset("Africa/Cairo")
    assert _offgrid([1776981600, 1777064400], DAY, cairo) == (0, None)


def _raising_offset(moment):
    raise OverflowError("no such date")


@pytest.mark.parametrize("utc_offset", [None, _raising_offset, lambda moment: None],
                         ids=["no-zone", "raises", "no-answer"])
def test_without_a_usable_zone_one_short_gap_is_still_a_day_or_a_week(utc_offset):
    days = [LONDON[("mar", 28)], LONDON[("mar", 29)], LONDON[("mar", 30)]]
    assert fill(_day_rows(days), ["host"], utc_offset=utc_offset).span == DAY
    weeks = [LONDON_SPRING[("mar", 16)], LONDON_SPRING[("mar", 23)], LONDON[("mar", 30)],
             LONDON_SPRING[("apr", 20)]]
    assert fill(_day_rows(weeks), ["host"], utc_offset=utc_offset).span == WEEK
    autumn = [LONDON[("oct", 25)], LONDON[("oct", 26)], LONDON_OCT_29]
    assert fill(_day_rows(autumn), ["host"], utc_offset=utc_offset).span == DAY


@pytest.mark.parametrize("first,last", [(27, 30), (23, 27)], ids=["spring", "autumn"])
def test_rows_binned_in_utc_days_still_infer_a_day_for_a_london_user(first, last):
    london = parse_splunk_tz(_captured_tz("london"))
    # UTC midnights: 1 March 2026 is 1772323200, 1 October 1790812800.
    base = 1772323200 if first == 27 else 1790812800
    days = [base + (d - 1) * DAY for d in (first, first + 1, last)]
    for times in (days, [days[0], days[-1]]):
        result = fill(_day_rows(times), ["host"], utc_offset=london)
        assert result.span == (DAY if len(times) == 3 else (last - first) * DAY)
        assert all(moment % DAY == 0 for moment in _filled(result))


def test_utc_days_two_apart_across_the_change_keep_utc_midnight():
    london = parse_splunk_tz(_captured_tz("london"))
    times = [UTC_OCT[20], UTC_OCT[21], UTC_OCT[23], UTC_OCT[24], UTC_OCT[26], UTC_OCT[27]]
    result = fill(_day_rows(times), ["host"], utc_offset=london)
    assert result.span == DAY
    assert _filled(result) == [UTC_OCT[22], UTC_OCT[25]]


# The clocks went forward in London at 01:00 UTC on 29 Mar 2026; a row an hour before.
BEFORE_SPRING = 1774746000 - 3600
H23 = 23 * 3600


@pytest.mark.parametrize("hours,zone", [
    ((0, 23), "utc"),
    ((-46, -23, 0, 46, 69), "london"),
    # The one 23-hour gap spans the change, but 46 hours beside it is no number of days.
    ((0, 23, 69), "london"),
    ((0, 23, 115), "london"),
    ((0, 23, 69), None),
    ((0, 23, 115), None),
    # Two short gaps cannot both be the one time a year the clocks go forward.
    ((0, 23, 70), None),
])
def test_rows_really_binned_at_23_hours_still_infer_23_hours(hours, zone):
    offset = parse_splunk_tz(_captured_tz(zone)) if zone else None
    times = [BEFORE_SPRING + h * 3600 for h in hours]
    assert infer_span(times, offset) == H23


def test_fill_infers_the_span_with_the_searchs_timezone():
    """Two rows 23 hours apart are a day only where the clocks changed between them.

    Without the zone they are one day anywhere, so this fails if fill drops it.
    """
    rows = _day_rows([LONDON[("mar", 29)], LONDON[("mar", 30)]])
    assert fill(rows, ["host"], utc_offset=parse_splunk_tz(_captured_tz("utc"))).span == H23
    assert fill(rows, ["host"], utc_offset=parse_splunk_tz(_captured_tz("london"))).span == DAY


def test_a_short_day_beside_a_gap_of_whole_days_is_still_a_day():
    # 23 days are also 24 times 23 hours, which must not pass for a 23-hour bin.
    london = parse_splunk_tz(_captured_tz("london"))
    times = [LONDON[("mar", 29)], LONDON[("mar", 30)], LONDON[("mar", 30)] + 23 * DAY]
    assert infer_span(times, london) == DAY


def test_two_equal_gaps_are_the_rows_own_width_even_across_a_change():
    # 73 hours is three London days over the clocks going back, but not twice running.
    london = parse_splunk_tz(_captured_tz("london"))
    october = LONDON[("oct", 25)]
    assert infer_span([october + n * 73 * 3600 for n in range(3)], london) == 73 * 3600


def test_without_a_zone_a_gap_no_clock_shift_explains_is_left_as_it_is():
    assert infer_span([0, DAY - 1000]) == DAY - 1000


def test_other_widths_are_inferred_as_before_across_a_change():
    london = parse_splunk_tz(_captured_tz("london"))
    october = 1792882800                     # 25 Oct 00:00 in London
    assert infer_span([october + n * 25 * 3600 for n in range(3)], london) == 25 * 3600
    assert infer_span([BEFORE_SPRING + n * 36 * 3600 for n in range(3)], london) == 36 * 3600
    assert infer_span([BEFORE_SPRING + n * 3600 for n in range(5)], london) == 3600
    assert infer_span([BEFORE_SPRING + n * 0.5 for n in range(3)], london) == 0.5


@pytest.mark.parametrize("zone", [None, "captured", "fixed"])
def test_inferring_from_extreme_times_raises_nothing(zone):
    offset = {None: None, "captured": parse_splunk_tz(_captured_tz("london")),
              "fixed": lambda moment: 0}[zone]
    assert infer_span([-1.7e308, 1.7e308], offset) is None
    assert infer_span([5.0, 5.0], offset) is None
    assert infer_span([0, 1.7976931348623157e308], offset) > 0
    assert infer_span([-1e300, 0, 1e300], offset) == 1e300


@pytest.mark.parametrize("first_utc_midnight", [1774137600, 1792281600],
                         ids=["spring-fortnight", "autumn-fortnight"])
def test_any_two_or_three_london_days_of_a_fortnight_infer_the_calendars_gap(first_utc_midnight):
    london = parse_splunk_tz(_captured_tz("london"))
    midnights = []
    for day in range(14):
        utc_midnight = first_utc_midnight + day * DAY
        midnights.append(int(utc_midnight - london(utc_midnight - 3600)))
    for size in (2, 3):
        for picked in itertools.combinations(range(14), size):
            gaps = collections.Counter(b - a for a, b in zip(picked, picked[1:]))
            days = max(gaps.items(), key=lambda item: (item[1], -item[0]))[0]
            rows = _day_rows(midnights[i] for i in picked)
            left_out = fill(rows, ["host"], utc_offset=london)
            assert left_out == fill(rows, ["host"], span=days * DAY, utc_offset=london), picked


# ---------------------------------------------------------------------------
# start= and end= cover the buckets that overlap [start, end), as timechart does
# (item 268)
# ---------------------------------------------------------------------------

def test_range_matches_timechart_for_an_aligned_window():
    # timechart span=1h over 1767225600..1767312000 gives 24 rows: latest is exclusive.
    grid = build_grid([1767232800], 3600, range_start=1767225600, range_end=1767312000)
    assert grid == [1767225600 + 3600 * i for i in range(24)]


def test_an_unaligned_start_keeps_the_bucket_that_holds_it():
    grid = build_grid([1767232800], 3600, range_start=1767227000, range_end=1767312000)
    assert grid[0] == 1767225600
    assert grid == [1767225600 + 3600 * i for i in range(24)]
    assert build_grid([300], 100, range_start=250) == [200, 300]
    assert build_grid([300], 100, range_start=1) == [0, 100, 200, 300]


def test_an_unaligned_end_keeps_the_bucket_that_holds_it():
    # This one also passes on the old inclusive rule: it covers the boundary.
    grid = build_grid([1767232800], 3600, range_start=1767225600, range_end=1767310000)
    assert grid[-1] == 1767308400 and len(grid) == 24
    assert build_grid([0], 100, range_end=100) == [0]
    assert build_grid([0], 100, range_end=101) == [0, 100]


def test_an_aligned_start_within_float_slack_adds_no_extra_bucket():
    # Guards the epsilon of the ceil: passes on the old code, cannot fail first.
    assert build_grid([0.3], 0.1, range_start=0.0) == pytest.approx([0.0, 0.1, 0.2, 0.3])


@pytest.mark.parametrize("start", range(0, 1001, 7))
def test_every_bucket_overlapping_the_window_is_added_and_no_other(start):
    # The "every bucket that overlaps [start, end)" claim of the docs, checked mechanically.
    for end in range(1000, 2001, 7):
        grid = build_grid([1000], 100, range_start=start, range_end=end)
        # Bucket starts on the 100-grid through the real row at 1000: the row itself
        # always stays; before it a bucket needs to overlap start, after it to begin before end.
        expected = ([b for b in range(0, 1000, 100) if b + 100 > start] + [1000]
                    + [b for b in range(1100, 2100, 100) if b < end])
        assert grid == expected, (start, end)


def test_a_zone_that_changes_at_midnight_gets_one_bucket_per_local_day_with_start():
    grid = build_grid([5 * DAY], DAY, range_start=0, utc_offset=_santiago_like)
    assert grid == sorted(set(grid))
    # The real row sits at 01:00 local, so the bucket that holds start (local 00:00 of
    # day 0) is the one that began at 01:00 the day before.
    assert grid[0] <= 0 < grid[1] and grid[-1] == 5 * DAY


def test_day_end_is_exclusive_in_local_days():
    london = _zone_offset("Europe/London")
    real = [LONDON[("oct", 23)], LONDON[("oct", 24)]]
    stop = build_grid(real, DAY, range_end=LONDON[("oct", 28)], utc_offset=london)
    assert stop == [LONDON[("oct", d)] for d in (23, 24, 25, 26, 27)]
    more = build_grid(real, DAY, range_end=LONDON[("oct", 28)] + 1, utc_offset=london)
    assert more == [LONDON[("oct", d)] for d in (23, 24, 25, 26, 27, 28)]


@pytest.mark.parametrize("span,digits", [(0.001, 3), (0.01, 2), (0.1, 1)])
def test_sub_second_edges_at_todays_epochs_are_neither_lost_nor_doubled(span, digits):
    # An epoch near 1.8e9 is held to about 2.4e-7 s, more than a millionth of a
    # sub-second span: stepping k spans from a real row landed a hair short of
    # start=, end= or the next row, and a bucket was added there, or lost.
    first = round(1767225600.123, digits)
    for k in range(1, 120):
        start = round(first - k * span, digits)
        end = round(first + k * span, digits)
        assert len(build_grid([first], span, range_start=start)) == k + 1, (k, "start")
        assert len(build_grid([first], span, range_end=end)) == k, (k, "end")
        assert len(build_grid([first, end], span)) == k + 1, (k, "interior")
    # Still a microsecond apart is a different moment: the bucket before keeps it.
    assert len(build_grid([first], span, range_start=first - 1e-6)) == 2
    assert len(build_grid([first], span, range_end=first + span + 1e-6)) == 2


# ---------------------------------------------------------------------------
# Option parsing: every refused value says what the option accepts
# ---------------------------------------------------------------------------

_HUGE = "9" * 5000


def _refusal(call, *args):
    with pytest.raises(FillContinuousError) as caught:
        call(*args)
    text = str(caught.value)
    assert "Illegal value" not in text
    return text


@pytest.mark.parametrize("name,ceiling", [
    ("maxbuckets", DEFAULT_MAX_BUCKETS),
    ("maxrows", DEFAULT_MAX_ROWS),
])
@pytest.mark.parametrize("value", [
    "0", "-1", "abc", "10.5", "1e3", "inf", "nan", "{x}", "1 2",
    "ten", _HUGE, "-" + _HUGE,
])
def test_parse_limit_refuses_a_value_outside_one_to_the_ceiling(name, ceiling, value):
    text = _refusal(parse_limit, name, value, ceiling)
    assert text.startswith("fillcontinuous %s=" % name)
    assert "from 1 to %d" % ceiling in text
    assert "lower" in text and "not raise" in text
    assert len(text) < 400            # a 5000-digit value is not echoed in full


@pytest.mark.parametrize("name,ceiling", [
    ("maxbuckets", DEFAULT_MAX_BUCKETS),
    ("maxrows", DEFAULT_MAX_ROWS),
])
@pytest.mark.parametrize("extra", [1, 10 ** 9])
def test_parse_limit_cannot_be_raised(name, ceiling, extra):
    assert "from 1 to %d" % ceiling in _refusal(
        parse_limit, name, str(ceiling + extra), ceiling)
    assert parse_limit(name, str(ceiling), ceiling) == ceiling


@pytest.mark.parametrize("value", ["", "   "])
def test_parse_limit_says_when_the_value_is_empty(value):
    text = _refusal(parse_limit, "maxbuckets", value, 100000)
    assert "is empty" in text and "leave" in text and "from 1 to 100000" in text


def test_parse_limit_accepts_what_the_sdk_validator_accepted():
    assert parse_limit("maxbuckets", None, 100000) == 100000
    for value, expected in [("1", 1), ("100000", 100000), (" 10 ", 10),
                            ("+10", 10), ("1_0", 10), (10, 10)]:
        assert parse_limit("maxbuckets", value, 100000) == expected
    assert parse_limit("maxrows", "1_0", 500000) == 10


@pytest.mark.parametrize("name", ["start", "end"])
def test_parse_range_bound_still_takes_an_underscore(name):
    # Only _time reads an underscore as text: the options keep what the SDK validator took.
    assert parse_range_bound(name, "1_0") == 10.0


@pytest.mark.parametrize("value", [0, -5, 100001, 10 ** 9])
def test_parse_limit_checks_numbers_too(value):
    assert "from 1 to 100000" in _refusal(parse_limit, "maxbuckets", value, 100000)


@pytest.mark.parametrize("name", ["start", "end"])
@pytest.mark.parametrize("value", ["-24h@h", "now", "abc", "0x10", "@d", "{x}"])
def test_parse_range_bound_explains_epoch_seconds(name, value):
    text = _refusal(parse_range_bound, name, value)
    assert text.startswith("fillcontinuous %s=" % name)
    assert "epoch seconds" in text
    assert "%s=1767225600" % name in text
    assert "relative_time" in text and "-24h@h" in text


@pytest.mark.parametrize("name", ["start", "end"])
@pytest.mark.parametrize("value", ["", "  "])
def test_parse_range_bound_says_when_the_value_is_empty(name, value):
    text = _refusal(parse_range_bound, name, value)
    assert "is empty" in text and "epoch seconds" in text and "leave" in text


@pytest.mark.parametrize("name", ["start", "end"])
@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "1e400", _HUGE])
def test_parse_range_bound_keeps_the_finite_refusal(name, value):
    assert "finite" in _refusal(parse_range_bound, name, value)


def test_parse_range_bound_accepts_what_float_accepted():
    assert parse_range_bound("start", None) is None
    for value, expected in [("1767225600", 1767225600.0), ("1767225600.5", 1767225600.5),
                            ("-5", -5.0), (" 7 ", 7.0), (3, 3), (2.5, 2.5)]:
        assert parse_range_bound("start", value) == expected


def test_parse_range_bound_does_not_echo_a_long_value():
    assert len(_refusal(parse_range_bound, "start", "x" * 5000)) < 700


def test_the_relative_time_advice_is_one_runnable_search():
    # The live test runs this text, so it must be the exact form observed to work.
    text = _refusal(parse_range_bound, "start", "-24h@h")
    assert ('[| makeresults | eval start=relative_time(now(), "-24h@h") '
            '| return start]') in text


@pytest.mark.parametrize("start,end", [(100, 100), (200, 100), (1767227000, 1767200000)])
def test_check_range_order_refuses_an_end_that_is_not_later(start, end):
    text = _refusal(check_range_order, start, end)
    assert "later than" in text and "end=%d" % end in text and "start=%d" % start in text


@pytest.mark.parametrize("bounds,typed,absent", [
    (("start",), ["end=1767200000", "start=earliest", "1767227000", "later end="],
     ["start=1767227000", "swap"]),
    (("end",), ["end=latest", "start=1767227000", "1767200000", "earlier start="],
     ["end=1767200000", "swap"]),
    (("start", "end"), ["start=earliest end=latest", "1767200000", "1767227000"],
     ["start=1767227000", "end=1767200000", "swap"]),
])
def test_check_range_order_names_the_keyword_for_a_bound_read_from_the_search(
        bounds, typed, absent):
    """The person typed start=earliest, not a number, and cannot swap a keyword."""
    text = _refusal(check_range_order, 1767227000, 1767200000, bounds)
    assert "later than" in text and len(text) < 256, text
    for part in typed:
        assert part in text, text
    for part in absent:
        assert part not in text, text
    assert check_range_order(1, 2, bounds) is None


def test_check_range_order_accepts_everything_else():
    assert check_range_order(None, None) is None
    assert check_range_order(1, None) is None
    assert check_range_order(None, 1) is None
    assert check_range_order(1, 2) is None
    assert check_range_order(1.5, 1.6) is None


def test_fill_refuses_an_inverted_range():
    rows = [{"_time": "1767225600", "host": "a"}]
    with pytest.raises(FillContinuousError, match="later than"):
        fill(rows, ["host"], span=3600, range_start=1767227000, range_end=1767200000)


@pytest.mark.parametrize("value", ["", "a b", "1abc", "{x}", "a\n", "x y" * 2000, "a,b", "%s"])
def test_parse_field_name_refuses_what_a_field_cannot_be_called(value):
    text = _refusal(parse_field_name, "marker", value)
    assert text.startswith("fillcontinuous marker=")
    assert len(text) < 500
    if value.strip():
        assert "letters, digits" in text and "marker=was_filled" in text
    else:
        assert "is empty" in text


@pytest.mark.parametrize("value", ["was_filled", "-x", ".x", "_x", "a-b.c_9"])
def test_parse_field_name_accepts_what_the_sdk_accepted(value):
    assert parse_field_name("marker", value) == value
    assert parse_field_name("marker", None) is None


def test_parse_field_list_splits_and_skips_empty_entries():
    assert parse_field_list(None) == []
    assert parse_field_list("host, sourcetype") == ["host", "sourcetype"]
    assert parse_field_list("host,,x,") == ["host", "x"]


@pytest.mark.parametrize("value", ["a b", "host, {y}", "1x"])
def test_parse_field_list_refuses_a_bad_entry(value):
    text = _refusal(parse_field_list, value)
    assert text.startswith("fillcontinuous by=")
    assert "letters, digits" in text and 'by "Cost Center"' in text


@pytest.mark.parametrize("value,named", [
    ("end=x", "end"), ("host, record=1", "record"), ("span=" + "\u65e5" * 300, "span"),
    ("logging_configuration=" + "z" * 300, "logging_configuration"),
])
def test_by_with_an_options_name_is_told_to_rename_not_to_quote(value, named):
    # by "end=x" would be read as the end= option, so that advice cannot help.
    options = ("end", "span", "record", "logging_configuration")
    text = _refusal(parse_field_list, value, options)
    assert text.startswith("fillcontinuous by= cannot use the field name %s=" % named), text
    assert "reads as the %s= option" % named in text, text
    assert text.endswith("Rename the field before this command and group by the new name."), text
    assert "Cost Center" not in text, text
    assert len(text.encode("utf-8")) <= 255, (len(text.encode("utf-8")), text)


@pytest.mark.parametrize("value", ["a=b", "endx=1", "End=x", "=end", "end"  " x"])
def test_by_with_any_other_name_is_still_told_to_quote_it(value):
    text = _refusal(parse_field_list, value, ("end",))
    assert 'by "Cost Center"' in text, text


@pytest.mark.parametrize("value", ["end=x", "span=" + "\u65e5" * 300,
                                   "logging_configuration=" + '"' * 300])
def test_no_group_field_names_the_quoted_name_read_as_an_option_and_fits(value):
    text = no_group_field_message(value)
    assert "was read as the %s= option" % value.partition("=")[0] in text, text
    assert text.endswith("rename it before this command."), text
    assert len(text.encode("utf-8")) <= 255, (len(text.encode("utf-8")), text)


def test_no_group_field_without_such_a_name_gives_the_example():
    text = no_group_field_message()
    assert text.endswith("for example: fillcontinuous span=1h by host, sourcetype"), text


def test_shown_cuts_and_cleans_a_value():
    assert shown("abc") == "abc"
    assert shown("a\nb\x00c") == "a?b?c"
    assert shown("x" * 40) == "x" * 40
    assert shown("x" * 41) == "x" * 40 + "..."
    assert shown("9" * 5000) == "9" * 40 + "..."


# splunkd cuts a search command's error text at 256 characters (observed on the
# dev Splunk: the by= message ended mid-word), so the advice has to come before
# that, even when the refused value is echoed at its longest.
_SPLUNKD_MESSAGE_LIMIT = 256
_LONG = "z" * 5000


@pytest.mark.parametrize("name", ["maxbuckets", "maxrows"])
@pytest.mark.parametrize("value", ["", "abc", "0", "-1", "1e3", _LONG, "9" * 5000, 10 ** 9, 2.5])
def test_every_limit_refusal_fits_what_splunkd_shows(name, value):
    text = _refusal(parse_limit, name, value, 1000000)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text


@pytest.mark.parametrize("name", ["start", "end"])
@pytest.mark.parametrize("value", ["", "-24h@h", _LONG, "inf", "nan", "1e400", "x\ny" * 100])
def test_every_range_bound_refusal_fits_what_splunkd_shows(name, value):
    text = _refusal(parse_range_bound, name, value)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text
    if value == "-24h@h" or value == _LONG:
        # The advice is the last thing in the message: it is what a cut loses.
        assert text.rstrip().endswith("return %s]" % name), text


# A long run of letters is a valid name, so the long value holds a space.
@pytest.mark.parametrize("value", ["", "a b", _LONG + " y", "{x}", "1x", "a\nb" * 100])
def test_every_field_name_refusal_fits_what_splunkd_shows(value):
    assert len(_refusal(parse_field_name, "marker", value)) < _SPLUNKD_MESSAGE_LIMIT
    if value.strip():
        text = _refusal(parse_field_list, value)
        assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text
        assert text.rstrip().endswith('by "Cost Center"'), text


def test_the_range_order_refusal_fits_what_splunkd_shows():
    text = _refusal(check_range_order, 1.7672256001234567e9, 1.7672256e-300)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text


@pytest.mark.parametrize("bounds,advice", [
    ((), "swap them if they were given the wrong way round."),
    (("start",), "Give a later end=, or pick a time range that starts earlier."),
    (("end",), "Give an earlier start=, or pick a time range that ends later."),
    (("start", "end"), "Pick a time range that ends after it starts."),
])
@pytest.mark.parametrize("start,end", [
    (1.7e308, -1.7e308), (1.797e308, 1.797e308), (-1.7e308, -1.797e308),
    (-1.797e308, -1.797e308),
])
def test_every_range_order_refusal_is_whole_for_any_finite_times(
        bounds, advice, start, end):
    text = _refusal(check_range_order, start, end, bounds)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, (len(text), text)
    assert text.endswith(advice), text
    # All four forms show a time the same way: its first 29 characters.
    for value in (start, end):
        assert str(int(value))[:29] + "..." in text, text
        assert str(int(value))[:30] not in text, text


def test_a_time_a_search_can_have_is_shown_whole_in_the_range_refusal():
    text = _refusal(check_range_order, 1767225600.123456, 1767225600.123455)
    assert "start=1767225600.123456" in text and "end=1767225600.123455" in text


# Review of item 269: every message that echoes a value it was given, not only
# the new option parsers, stays inside what splunkd shows.
@pytest.mark.parametrize("start,end", [
    (-1e300, -1e301), (1e300, 1e299), (1767225600.5, 1767225600.25),
])
def test_the_range_order_refusal_cuts_huge_bounds(start, end):
    text = _refusal(check_range_order, start, end)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text
    assert text.rstrip().endswith("wrong way round."), text


_LONG_NAME = "a" * 300


# splunkd counts the cut in UTF-8 bytes: on the dev Splunk a calendar refusal of
# 246 characters that echoed 40 Arabic digits (two bytes each) ended at
# "| stats sum". These texts take 2, 3 and 4 bytes a character.
_WIDE = ["\u00e9" * 300, "\u5e97\u8217" * 150, "\U0001f600" * 300]
_OPTIONS = ["span", "fillvalue", "marker", "start", "end", "maxbuckets", "maxrows", "by"]


def _bytes(text):
    return len(text.encode("utf-8"))


@pytest.mark.parametrize("wide", _WIDE, ids=["2-byte", "3-byte", "4-byte"])
@pytest.mark.parametrize("refuse,ending", [
    (lambda wide: _refusal(parse_range_bound, "start", wide), "return start]"),
    (lambda wide: _refusal(parse_limit, "maxrows", wide, 1000000), "not raise it."),
    (lambda wide: _refusal(parse_field_name, "marker", wide + " y"), "marker=was_filled."),
    (lambda wide: _refusal(parse_field_list, wide + " y"), 'by "Cost Center"'),
    (lambda wide: _refusal(check_marker, "__mv_" + wide, ["host"]), "marker=was_filled."),
    (lambda wide: _refusal(check_marker, wide, [wide]), "marker=was_filled."),
    (lambda wide: _refusal(
        fill, [{"_time": "0", "host": "a", wide: "1"}], ["host"], 3600, "0", None, None,
        wide), "before this command."),
    (lambda wide: refused_options_message([("unknown", wide, wide)] * 3, _OPTIONS),
     "maxrows, by."),
], ids=["start", "maxrows", "marker", "by", "marker-mv", "marker-by", "marker-taken",
        "options"])
def test_a_refusal_that_echoes_non_ascii_text_fits_in_bytes(wide, refuse, ending):
    text = refuse(wide)
    assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)
    assert text.rstrip().endswith(ending), text


def test_an_echoed_value_is_cut_between_characters_not_inside_one():
    # 40 bytes are 13 whole three-byte characters and a third of the next.
    assert shown("\u5e97" * 14) == "\u5e97" * 13 + "..."
    assert shown("\u5e97" * 13) == "\u5e97" * 13
    assert shown("a" * 40) == "a" * 40
    assert shown("a" * 41) == "a" * 40 + "..."
    # Half a surrogate pair cannot be encoded; it is replaced, not raised on.
    assert shown("\ud800" * 41) == "?" * 40 + "..."


_WIDE_NAMES = ["\u5e97\u8217\u30b3\u30fc\u30c9%d" % n for n in range(30)]


@pytest.mark.parametrize("missing,candidates,ending", [
    (["zone"], _WIDE_NAMES, " more."),
    (_WIDE_NAMES, [], "Check the spelling and case."),
    (["'" + "\u5e97" * 12, "\u540d" * 12 + "'"], ["\u5e97" * 12 + " " + "\u540d" * 12],
     'Use double quotes: by "Cost Center".'),
    # No room for even one of the rows' fields, so the general advice stays.
    (["\u5e97" * 12, "\u540d" * 12, "\u8217" * 12], ["\U0001f600" * 10],
     "Check the spelling and case."),
], ids=["fields-listed", "many-missing", "quoting-slip", "no-room-for-a-field"])
def test_the_missing_field_refusal_fits_in_bytes(missing, candidates, ending):
    text = _refusal(check_group_fields_present, missing, set(), candidates)
    assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)
    assert text.endswith(ending), text


@pytest.mark.parametrize("marker,group", [
    ("__mv_" + _LONG_NAME, ["host"]),
    (_LONG_NAME, [_LONG_NAME]),
    ("_time", ["host"]),
])
def test_every_marker_refusal_fits_what_splunkd_shows(marker, group):
    text = _refusal(check_marker, marker, group)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text
    assert text.rstrip().endswith("marker=was_filled."), text


def test_a_marker_the_results_have_fits_what_splunkd_shows():
    rows = [{"_time": "0", "host": "a", _LONG_NAME: "1"}]
    text = _refusal(fill, rows, ["host"], 3600, "0", None, None, _LONG_NAME)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text
    assert text.rstrip().endswith("before this command."), text


@pytest.mark.parametrize("value", [
    "x" * 300, "1" + "x" * 300, "1" + "mon" * 100, "0" * 300 + "s",
    "a\nb" * 100, "{x}", "9" * 400 + "s", "abc" * 100, " " * 300, "\u00b5" * 300,
])
def test_every_span_refusal_fits_what_splunkd_shows(value):
    text = _refusal(parse_span, value)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text
    assert "\n" not in text


@pytest.mark.parametrize("value", ["9" * 400 + "s", "9" * 310 + "w", "1e400"])
def test_a_span_too_large_to_represent_is_refused(value):
    # float() turns these into inf: one bucket, start= and end= dropped.
    with pytest.raises(FillContinuousError):
        parse_span(value)


def test_a_tiny_span_is_not_shown_as_zero():
    rows = [{"_time": "0", "host": "a"}]
    text = _refusal(fill, rows, ["host"], 1e-10, "0", 0, 10)
    assert "span=0.0 " not in text and "span=1e-10 " in text, text


def test_a_huge_span_in_the_bucket_refusal_is_cut():
    rows = [{"_time": "0", "host": "a"}]
    text = _refusal(fill, rows, ["host"], 1e250, "0", -1e300, 1e300)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text


# ---------------------------------------------------------------------------
# start=earliest and end=latest (item 270)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,text", [
    ("start", "earliest"), ("start", "EARLIEST"), ("start", " earliest "),
    ("end", "latest"), ("end", "Latest"), ("end", "\tlatest\n"),
])
def test_is_search_bound_takes_the_keyword_for_its_own_option(name, text):
    assert is_search_bound(name, text) is True


@pytest.mark.parametrize("name,text", [
    ("start", "latest"), ("end", "earliest"), ("start", ""), ("start", None),
    ("start", "1767225600"), ("end", "-24h@h"), ("start", "now"),
    ("start", 5), ("end", ["latest"]), ("start", "earliest now"),
])
def test_is_search_bound_refuses_everything_else(name, text):
    assert is_search_bound(name, text) is False


@pytest.mark.parametrize("name,value,expected", [
    ("start", 1797458400.0, 1797458400.0),
    ("start", "1797458400.000000000", 1797458400.0),
    ("start", "1767225600.123000000", 1767225600.123),
    ("end", 1797541200, 1797541200.0),
    ("end", "1797541200.000000000", 1797541200.0),
    ("start", None, None), ("start", "", None), ("end", None, None), ("end", "", None),
    ("start", 0, None), ("start", "0.000", None), ("start", -1, None),
    ("end", "+Infinity", None), ("end", float("inf"), None), ("end", "inf", None),
    # What splunkd reports as the latest time of a tstats or mstats search whose
    # where clause has earliest= and no latest=.
    ("end", "2147483647.000000000", None), ("end", "2147483647.000", None),
    ("end", "2147483647", None), ("end", 2147483647, None),
    # Only that number, and only as the latest time.
    ("end", "2147483646.000", 2147483646.0), ("end", "2147483648.000", 2147483648.0),
    ("start", "2147483647.000", 2147483647.0),
])
def test_search_bound_reads_what_the_info_file_holds(name, value, expected):
    assert search_bound(name, value) == expected


@pytest.mark.parametrize("name,value", [
    ("start", "abc"), ("start", "nan"), ("end", "nan"), ("start", True), ("end", False),
    ("start", [1]), ("end", {"a": 1}), ("start", "9" * 5000), ("end", "x\ny" * 100),
    ("start", "1e400"), ("start", "+Infinity"), ("end", "-inf"), ("end", "-Infinity"),
    ("start", "\ud800"), ("end", "\ud800"), ("start", b"12"), ("start", 1e400),
])
def test_search_bound_refuses_a_hostile_value_by_name(name, value):
    field = {"start": "_search_et", "end": "_search_lt"}[name]
    text = _refusal(search_bound, name, value)
    assert field in text and "epoch seconds" in text
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text
    assert "\ud800" not in text and "9" * 50 not in text and "\n" not in text


def test_search_bound_echoes_the_bad_value_it_was_given():
    text = _refusal(search_bound, "start", "abc")
    assert text == (
        "fillcontinuous start=earliest cannot use the search's earliest time, "
        "_search_et=abc: it is not epoch seconds. Give epoch seconds instead, "
        "for example start=1767225600.")
    assert "_search_lt=abc" in _refusal(search_bound, "end", "abc")
    assert "end=latest" in _refusal(search_bound, "end", "abc")


@pytest.mark.parametrize("name,keyword", [("start", "earliest"), ("end", "latest")])
def test_the_refusal_of_a_relative_time_names_the_keyword(name, keyword):
    text = _refusal(parse_range_bound, name, "-24h@h")
    assert ("fillcontinuous %s=-24h@h is not epoch seconds. Use %s=1767225600, "
            "%s=%s for the search's own time, or a subsearch: [| makeresults"
            % (name, name, name, keyword)) in text
    assert text.endswith("return %s]" % name)


@pytest.mark.parametrize("name,keyword", [("start", "earliest"), ("end", "latest")])
def test_the_core_never_treats_the_keyword_as_a_number(name, keyword):
    # Only the command can resolve it, from the search's info file.
    assert "epoch seconds" in _refusal(parse_range_bound, name, keyword)


def test_all_time_notes_say_which_end_fell_back_and_why():
    # Not "All time": a where clause with only earliest= or latest= gets them too.
    assert all_time_note("start") == (
        "fillcontinuous start=earliest: the search has no earliest time, so filling "
        "starts at the first bucket with data. To fill further back, give the search "
        "an earliest time (for tstats or mstats, earliest= in the where clause).")
    assert all_time_note("end") == (
        "fillcontinuous end=latest: the search has no latest time, so filling ends "
        "at the last bucket with data. To fill further on, give the search a latest "
        "time (for tstats or mstats, latest= in the where clause).")
    for name in ("start", "end"):
        assert len(all_time_note(name).encode("utf-8")) < 256


def test_an_end_typed_as_the_no_latest_time_number_is_still_that_date():
    assert parse_range_bound("end", "2147483647") == 2147483647.0


# ---------------------------------------------------------------------------
# Options the command does not take, or takes with a value it refuses (item 273)
# ---------------------------------------------------------------------------

VALID_OPTIONS = ["span", "fillvalue", "marker", "start", "end", "maxbuckets", "maxrows", "by"]


def test_an_unknown_option_gets_the_closest_name_and_the_whole_list():
    text = refused_options_message([("unknown", "maxbucket", "10")], VALID_OPTIONS)
    assert text.startswith("Unrecognized option: maxbucket=10 (did you mean maxbuckets?).")
    assert text.endswith("fillcontinuous takes these options: " + ", ".join(VALID_OPTIONS) + ".")


def test_an_unknown_option_with_no_close_name_still_gets_the_list():
    text = refused_options_message([("unknown", "zzzzzz", "1")], VALID_OPTIONS)
    assert "did you mean" not in text
    assert text.startswith("Unrecognized option: zzzzzz=1.")
    assert ", ".join(VALID_OPTIONS) in text


def test_the_closest_name_ignores_case():
    text = refused_options_message([("unknown", "Span", "1h")], VALID_OPTIONS)
    assert "did you mean span?" in text


def test_several_unknown_options_are_reported_together_once():
    text = refused_options_message(
        [("unknown", "maxbucket", "10"), ("unknown", "zzzzzz", "1"), ("unknown", "fillvalu", "x")],
        VALID_OPTIONS,
    )
    assert text.startswith("Unrecognized options: maxbucket=10 (did you mean maxbuckets?), "
                           "zzzzzz=1, fillvalu=x (did you mean fillvalue?).")
    assert text.count("fillcontinuous takes these options") == 1


def test_a_long_run_of_unknown_options_is_cut_and_counted():
    refused = [("unknown", "o%d" % n, "1") for n in range(40)]
    text = refused_options_message(refused, VALID_OPTIONS)
    assert "o0=1" in text and "o39=1" not in text
    assert re.search(r"o\d+=1 and \d+ more\. fillcontinuous takes", text), text
    named = len(re.findall(r"o\d+=1", text))
    assert "and %d more" % (40 - named) in text
    assert len(text) <= 255
    assert text.endswith(", ".join(VALID_OPTIONS) + ".")


# splunkd shows 255 characters of an error: the list of options, which is the
# advice, comes last and must survive the longest names, values and suggestions.
LONGEST = "x" * 300


@pytest.mark.parametrize("refused", [
    [("unknown", "logging_configuratio" + LONGEST, LONGEST)],
    [("unknown", "logging_configuratio", LONGEST)] * 2,
    [("unknown", "show_configuratio", LONGEST), ("unknown", "logging_configuratio", LONGEST)]
    + [("unknown", "maxbucket", LONGEST)] * 30,
    [("illegal", "logging_level", LONGEST)] * 10,
    [("illegal", "logging_configuration", LONGEST), ("illegal", "record", LONGEST)],
    [("illegal", "record", LONGEST)],
    [("illegal", "record", LONGEST)] * 10,
])
def test_a_refusal_of_options_fits_what_splunkd_shows_with_its_advice_last(refused):
    text = refused_options_message(refused, VALID_OPTIONS, ["record", "logging_level",
                                                              "logging_configuration",
                                                              "show_configuration"])
    assert len(text) <= 255, (len(text), text)
    if refused[0][0] == "unknown":
        assert text.endswith("fillcontinuous takes these options: "
                             + ", ".join(VALID_OPTIONS) + ".")
        if len(refused[0][1]) < 40:
            assert "(did you mean logging_configuration?)" in text \
                or "(did you mean show_configuration?)" in text, text
    else:
        assert re.search(r"\(use [^)]+\)( and \d+ more)?\.$", text), text
    if len(refused) > 1:
        assert re.search(r" and \d+ more", text) or text.count("x...") == len(refused), text


def test_an_illegal_value_is_named_with_what_the_option_takes():
    assert refused_options_message([("illegal", "record", "maybe")], VALID_OPTIONS) == (
        "Illegal value: record=maybe (use false, or leave it out: recording is not supported).")
    assert refused_options_message(
        [("illegal", "show_configuration", "maybe")], VALID_OPTIONS) == (
        "Illegal value: show_configuration=maybe (use true or false).")
    assert refused_options_message([("illegal", "logging_level", "x}")], VALID_OPTIONS) == (
        "Illegal value: logging_level=x} "
        "(use DEBUG, INFO, WARNING, ERROR, CRITICAL or NOTSET).")
    assert "a file name in the app's local or default folder" in refused_options_message(
        [("illegal", "logging_configuration", "/etc/passwd")], VALID_OPTIONS)


def test_several_illegal_values_are_said_together():
    text = refused_options_message(
        [("illegal", "record", "maybe"), ("illegal", "show_configuration", "no{")],
        VALID_OPTIONS)
    assert text == ("Illegal values: record=maybe (use false, or leave it out: recording is not "
                    "supported), show_configuration=no{ (use true or false).")


def test_an_unknown_option_is_reported_before_an_illegal_value():
    # Both would not fit in what splunkd shows; the command's other refusals
    # report the first wrong option too.
    text = refused_options_message(
        [("illegal", "record", "maybe"), ("unknown", "maxbucket", "10")], VALID_OPTIONS)
    assert "Illegal" not in text
    assert text.startswith("Unrecognized option: maxbucket=10 (did you mean maxbuckets?).")


def test_a_hostile_name_or_value_is_cleaned_and_cut():
    text = refused_options_message(
        [("unknown", "a\nb" + "x" * 500, "9" * 5000)], VALID_OPTIONS)
    assert "\n" not in text
    assert len(text) <= 255
    assert "{" not in refused_options_message([("unknown", "a", "1")], VALID_OPTIONS)
    text = refused_options_message([("unknown", "a\ud800", "\u2028\x85")], VALID_OPTIONS)
    assert text.startswith("Unrecognized option: a?=??.")


@pytest.mark.parametrize("value", [
    "logging.conf", "fillcontinuous.logging.conf", "my conf.ini", "..conf",
])
def test_a_bare_file_name_is_one(value):
    assert is_bare_file_name(value)


@pytest.mark.parametrize("value", [
    "", ".", "..", "/etc/passwd", "../../../etc/passwd", "local/logging.conf",
    "..\\..\\x.conf", "C:x.conf", "a\x00b", "a\nb", "\ud800",
])
def test_a_path_is_not_a_bare_file_name(value):
    assert not is_bare_file_name(value)


# ---------------------------------------------------------------------------
# A group-by field that is on no row (a misspelling or the wrong case)
# ---------------------------------------------------------------------------

def _absent_rows():
    return [
        {"_time": "1767225600", "host": "web01", "count": "10"},
        {"_time": "1767225600", "host": "web02", "count": "20"},
        {"_time": "1767232800", "host": "web01", "count": "30"},
    ]


@pytest.mark.parametrize("typed,suggested", [("hots", "host"), ("Host", "host"), ("HOST", "host")])
def test_a_group_field_on_no_row_is_refused_with_the_closest_real_field(typed, suggested):
    with pytest.raises(FillContinuousError) as raised:
        fill(_absent_rows(), [typed], span=3600)
    text = str(raised.value)
    assert text == (
        "fillcontinuous cannot group by %s (did you mean %s?): no row with a _time "
        "has that field, so it cannot tell series apart." % (typed, suggested)), text
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text


def test_a_group_field_on_no_row_with_no_close_field_lists_the_fields_the_rows_have():
    with pytest.raises(FillContinuousError) as raised:
        fill(_absent_rows(), ["zzzzzz"], span=3600)
    text = str(raised.value)
    assert "zzzzzz" in text and "did you mean" not in text, text
    # host is a real field the person may have meant, so it is offered too.
    assert text.endswith("The rows have: host, count."), text


def test_the_second_of_two_group_fields_is_checked_too():
    with pytest.raises(FillContinuousError) as raised:
        fill(_absent_rows(), ["host", "sourcetype"], span=3600)
    assert "group by sourcetype:" in str(raised.value)


def test_every_missing_group_field_is_named_in_one_message_with_its_match():
    rows = [dict(r, region="eu") for r in _absent_rows()]
    with pytest.raises(FillContinuousError) as raised:
        fill(rows, ["hots", "regoin", "zzz", "hots"], span=3600)
    text = str(raised.value)
    assert text.startswith(
        "fillcontinuous cannot group by hots (did you mean host?), regoin (did you "
        "mean region?), zzz: no row with a _time has these fields, so they cannot "
        "tell series apart."), text
    # Named once although typed twice; the list is there for the one with no match.
    assert text.count("hots") == 1, text
    assert text.endswith("The rows have: host, count, region."), text
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text


def test_a_group_field_only_on_rows_without_a_time_is_refused():
    # Those rows are passed through, not filled: the filled rows would still
    # merge every series, so the field is as absent as a misspelt one.
    rows = _absent_rows() + [{"host": "web03", "region": "eu"}]
    with pytest.raises(FillContinuousError) as raised:
        fill(rows, ["host", "region"], span=3600)
    assert "group by region: no row with a _time has that field" in str(raised.value)


def test_a_missing_group_field_with_no_other_field_to_list_says_what_to_check():
    rows = [{"_time": "1767225600", "host": "a"}, {"_time": "1767232800", "host": "b"}]
    with pytest.raises(FillContinuousError) as raised:
        fill(rows, ["host", "zzz"], span=3600)
    assert str(raised.value).endswith("tell series apart. Check the spelling and case.")


def test_a_group_field_on_only_some_rows_is_still_a_series_and_stays_absent():
    rows = _absent_rows()
    rows[0]["region"] = "eu"
    result = fill(rows, ["host", "region"], span=3600)
    assert result.filled_count > 0
    assert any("region" not in r for r in result.records if r["host"] == "web02")


def test_a_group_field_that_is_empty_on_every_row_is_present_not_absent():
    rows = [dict(r, region="") for r in _absent_rows()]
    assert fill(rows, ["host", "region"], span=3600).filled_count > 0


def test_a_group_field_missing_is_not_refused_when_no_row_has_a_time():
    rows = [{"host": "a"}, {"host": "b"}]
    result = fill(rows, ["hots"], span=3600)
    assert result.records == rows and result.skipped_count == 2


def test_an_empty_input_is_not_refused_for_its_group_field():
    assert fill([], ["hots"], span=3600).records == []


def test_the_suggestion_is_never_another_group_field():
    # host is already a group-by field, so offering it again would not help.
    with pytest.raises(FillContinuousError) as raised:
        fill(_absent_rows(), ["host", "hots"], span=3600)
    text = str(raised.value)
    assert "did you mean" not in text and text.endswith("The rows have: count."), text


_LONG_NAME = "m" * 60


@pytest.mark.parametrize("typed,reals", [
    (["h" * 300], ["host"]),
    (["hots"], ["x" * 300]),
    (["a\nb" * 100, "zzz"], ["q" * 100]),
    (["zzz"], ["f%03d%s" % (i, "x" * 80) for i in range(200)]),
    # A long match beside an unmatched name: no room for the list, so the
    # general advice comes last instead.
    ([_LONG_NAME[:-1] + "x", _LONG_NAME[:-2] + "yy", "zzz"], [_LONG_NAME, "n" * 60]),
    (["%s%d" % ("k" * 50, i) for i in range(50)], ["host"]),
])
def test_the_group_field_refusal_fits_what_splunkd_shows_with_its_advice_last(typed, reals):
    rows = [{"_time": "1767225600", "host": "a"}, {"_time": "1767232800", "host": "b"}]
    for row in rows:
        row.update((real, "v") for real in reals)
    with pytest.raises(FillContinuousError) as raised:
        fill(rows, typed, span=3600)
    text = str(raised.value)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, (len(text), text)
    assert "\n" not in text
    assert text.endswith("tell series apart.") or text.endswith("Check the spelling and case.") \
        or " The rows have: " in text and text.endswith("."), text


# ---------------------------------------------------------------------------
# quoted group-by names (#300)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("host", ["host"]),
    ("host,sourcetype", ["host", "sourcetype"]),
    (" host , sourcetype ", ["host", "sourcetype"]),
    ('"Region, Zone"', ["Region, Zone"]),
    ('"Region,Zone"', ["Region,Zone"]),
    ('"Cost Center",', ["Cost Center"]),
    ('"Cost Center",host', ["Cost Center", "host"]),
    ('a,"b,c"', ["a", "b,c"]),
    ('"a\\"b"', ['a"b']),
    ('"a\\\\b"', ["a\\b"]),
    ('""', []),
    (",,", []),
    ('"a,b', ["a,b"]),
    ('"a\\', ["a\\"]),
])
def test_split_field_token_keeps_a_quoted_name_whole(raw, expected):
    assert split_field_token(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("host", "host"),
    ('"a b"', "a b"),
    ('zz="a b"', "zz=a b"),
    ('"Region, Zone"', "Region, Zone"),
    ('"a\\"b"', 'a"b'),
])
def test_unquoted_is_what_splunkd_puts_in_args(raw, expected):
    assert unquoted(raw) == expected


def test_bare_field_tokens_returns_the_raw_text_of_the_bare_words():
    args = ["span=1h", "by", "Region, Zone"]
    raw = ["span=1h", "by", '"Region, Zone"']
    assert bare_field_tokens(args, raw, ["by", "Region, Zone"]) == ["by", '"Region, Zone"']


def test_bare_field_tokens_skips_an_option_with_a_quoted_value():
    args = ["zz=a b", "host"]
    raw = ['zz="a b"', "host"]
    assert bare_field_tokens(args, raw, ["host"]) == ["host"]


def test_bare_field_tokens_accepts_a_leading_command_name_in_raw_args_only():
    args = ["span=1h", "host"]
    raw = ["fillcontinuous", "span=1h", "host"]
    assert bare_field_tokens(args, raw, ["host"]) == ["host"]


@pytest.mark.parametrize("args,raw,fieldnames", [
    (None, None, ["host"]),
    (["host"], None, ["host"]),
    (["host"], "host", ["host"]),
    (["host"], [], ["host"]),
    (["a", "b"], ["a"], ["a", "b"]),
    (["host"], ["other"], ["host"]),
    (["host"], [1], ["host"]),
    (["host"], ["host"], ["something else"]),
    ("host", ["host"], ["host"]),
    (["host"], ["host"], None),
])
def test_bare_field_tokens_says_fall_back_when_the_lists_do_not_line_up(args, raw, fieldnames):
    assert bare_field_tokens(args, raw, fieldnames) is None


def test_a_field_name_with_a_comma_or_space_is_shown_as_it_must_be_typed():
    with pytest.raises(FillContinuousError) as caught:
        check_group_fields_present(["Region, Zon"], set(), ["Region, Zone", "count"])
    assert str(caught.value).startswith(
        'fillcontinuous cannot group by "Region, Zon" (did you mean "Region, Zone"?): ')


def test_the_rows_have_list_quotes_the_names_that_need_it():
    with pytest.raises(FillContinuousError) as caught:
        check_group_fields_present(["zzzz"], set(), ["Region, Zone", "count"])
    assert 'The rows have: "Region, Zone", count.' in str(caught.value)


def _group_refusal(group_fields, candidates, seen=()):
    with pytest.raises(FillContinuousError) as caught:
        check_group_fields_present(group_fields, set(seen), candidates)
    return str(caught.value)


def test_a_single_quoted_name_split_by_splunk_is_pieced_back_in_the_advice():
    # splunkd leaves single quotes on: 'Region, Zone' reaches the command as
    # the two names 'Region and Zone'.
    text = _group_refusal(["'Region", "Zone'"], ["Region, Zone", "count"])
    assert 'Use double quotes: by "Region, Zone"' in text, text
    assert "Check the spelling" not in text and "The rows have" not in text, text
    assert text.endswith("."), text


def test_the_pieced_name_takes_the_spelling_of_the_field_the_rows_have():
    text = _group_refusal(["'cost", "center'"], ["Cost Center", "count"])
    assert 'by "Cost Center"' in text, text


def test_a_single_quoted_name_that_no_row_has_gets_the_general_example():
    text = _group_refusal(["'Cost", "Center'"], ["host", "count"])
    assert 'Use double quotes: by "Cost Center"' in text, text


def test_a_single_quoted_one_word_name_is_advised_without_quotes_it_does_not_need():
    text = _group_refusal(["'host'"], ["host", "count"])
    assert "Use double quotes" in text and "by host" in text, text
    assert "'host'" in text.split(":")[0], text


@pytest.mark.parametrize("names", [["'Region"], ["Zone'"], ["'"], ["a'", "'b"]])
def test_a_name_with_one_stray_single_quote_gets_the_double_quote_advice(names):
    text = _group_refusal(names, ["host", "count"])
    assert "Use double quotes" in text, text
    assert "Check the spelling" not in text, text


def test_the_middle_words_of_a_single_quoted_name_are_not_taken_for_misspellings():
    # 'Server Host Name' arrives as 'Server, Host and Name': Host is a third of
    # the name, so "did you mean host?" and the spelling advice would mislead.
    text = _group_refusal(
        ["'Server", "Host", "Name'"], ["Server Host Name", "host", "count"])
    assert 'Use double quotes: by "Server Host Name".' in text, text
    assert text.endswith('by "Server Host Name".'), text
    assert "did you mean" not in text and "The rows have" not in text, text


def test_a_later_single_quoted_name_is_pieced_back_when_the_first_is_not_a_field():
    text = _group_refusal(
        ["'a", "b'", "'Region", "Zone'"], ["Region Zone", "count"])
    assert 'Use double quotes: by "Region Zone".' in text, text


def test_a_name_quoted_whole_takes_the_spelling_of_the_field_the_rows_have():
    text = _group_refusal(["'Host'"], ["host", "count"])
    assert text.endswith("Use double quotes: by host."), text


def test_a_single_quote_inside_a_name_is_not_taken_for_a_quoting_slip():
    text = _group_refusal(["O'Brien"], ["host", "count"])
    assert "double quotes" not in text, text
    assert "The rows have: host, count." in text, text


def test_a_misspelling_beside_a_quoting_slip_still_lists_the_rows_fields():
    text = _group_refusal(["zzzz", "'Region", "Zone'"], ["Region, Zone", "count"])
    assert "Use double quotes" in text and "The rows have:" in text, text
    assert len(text) <= 255, text


def test_the_quoting_advice_fits_what_splunkd_shows_with_the_longest_names():
    long = "x" * 500
    for names, candidates in (
            (["'" + long], ["host"]),
            (["'" + long, long + "'"], [long + ", " + long]),
            (["'" + long, "b'", "zzzz"], ["host"] + [long] * 5)):
        text = _group_refusal(names, candidates)
        assert len(text) <= 255, (len(text), text)
        assert "Use double quotes" in text, text
        assert text.endswith("."), text


def test_the_quoting_advice_fits_beside_a_long_misspelling_named_first():
    # The misspelling comes first and has a "did you mean" as long as it: the
    # single-quoted name the advice is about must still be named, and fit.
    # A space makes both names print quoted: 259 characters before the fix.
    long = "x" * 300
    text = _group_refusal([long + " ?", "'Cost", "Center'"], [long + " ", "count"])
    assert len(text) <= 255, (len(text), text)
    assert text.startswith("fillcontinuous cannot group by 'Cost, Center'"), text
    assert text.endswith('Use double quotes: by "Cost Center".'), text


def test_names_with_long_quoted_candidates_still_fit_what_splunkd_shows():
    names = ["Cost Center %d, Zone" % n for n in range(40)]
    with pytest.raises(FillContinuousError) as caught:
        check_group_fields_present(["zzzz"], set(), names)
    assert len(str(caught.value)) <= 255
    assert str(caught.value).endswith(".")


def _quoted(*raw):
    return quoted_equals_args([unquoted(word) for word in raw], list(raw))


@pytest.mark.parametrize("raw,expected", [
    (('by', '"a=b"'), {"a=b"}),
    (('"a=b"',), {"a=b"}),
    (('by', '"a="b'), {"a=b"}),                 # the first = decides, not the quotes around b
    (('by', 'a=b'), set()),
    (('by', 'a="b=c"'), set()),                 # only the second = is quoted
    (('by', '"a"=b'), set()),
    (('by', 'host'), set()),
    (('"a=b"', 'by', 'host'), set()),           # before by, where options stand
    (('"a=b"', 'BY', 'host'), set()),
    (('"a=b"', '" by "', 'host'), set()),
    (('by', '"a=b"', 'a=b'), set()),            # typed both ways
    (('"a=b"', 'by', '"a=b"'), set()),
    (('"c=d"', 'by', '"a=b"'), {"a=b"}),
])
def test_quoted_equals_args_are_those_whose_first_equals_was_quoted(raw, expected):
    assert _quoted(*raw) == expected


def test_bare_field_tokens_falls_back_on_a_word_that_is_not_text():
    assert bare_field_tokens(["1"], [1], ["1"]) is None


def test_quoted_equals_args_accepts_a_leading_command_name_in_raw_args():
    assert quoted_equals_args(["by", "a=b"], ["fillcontinuous", "by", '"a=b"']) == {"a=b"}


@pytest.mark.parametrize("args,raw", [
    (None, None),
    (["a=b"], None),
    (["a=b"], '"a=b"'),
    (["a=b"], []),
    (["by", "a=b"], ['"a=b"']),
    (["a=b"], ['"c=d"']),
    (["a=b"], [1]),
    ([1], ['"a=b"']),
])
def test_quoted_equals_args_is_empty_when_the_lists_do_not_line_up(args, raw):
    assert quoted_equals_args(args, raw) == frozenset()


def test_bare_field_tokens_keeps_the_names_with_equals_it_is_told_are_fields():
    args = ["span=1h", "by", "a=b"]
    raw = ["span=1h", "by", '"a=b"']
    assert bare_field_tokens(args, raw, ["by", "a=b"], {"a=b"}) == ["by", '"a=b"']
    assert bare_field_tokens(args, raw, ["by"]) == ["by"]
    assert bare_field_tokens(args, raw, ["by", "a=b"]) is None


def test_a_field_name_with_an_equals_sign_is_shown_as_it_must_be_typed():
    text = _group_refusal(["a=c"], ["a=b", "count"])
    assert text.startswith('fillcontinuous cannot group by "a=c" (did you mean "a=b"?): '), text
    assert 'The rows have: "a=b", count.' in _group_refusal(["zzzz"], ["a=b", "count"])


def test_a_long_field_name_with_an_equals_sign_fits_what_splunkd_shows():
    long = "a=" + "\u65e5" * 300
    text = _group_refusal([long], ["a=" + "\u65e5" * 299, "count"])
    assert len(text.encode("utf-8")) <= 255, text
    assert text.endswith("."), text


@pytest.mark.parametrize("args,expected", [
    (["by", "'a=b'"], {"'a=b'"}),
    (["'a=b'"], {"'a=b'"}),
    (["BY", " by ", "'a=b'"], {"'a=b'"}),
    # Every piece of a quoted run that holds "=", and no other.
    (["by", "'a=b", "c'"], {"'a=b"}),
    (["by", "'a", "b=c", "d'"], {"b=c"}),
    (["by", "'a=b", "c=d'"], {"'a=b", "c=d'"}),
    # A piece in the middle is inside the quotes, whatever it holds.
    (["by", "'a", "x'=y", "z'"], {"x'=y"}),
    # A quote never closed claims only the text that carries it.
    (["by", "'a=b"], {"'a=b"}),
    (["by", "'a", "b=c"], set()),
    # Before by, options stand, also for a text typed on both sides.
    (["'a=b'", "by", "host"], set()),
    (["'a=b'", "by", "'a=b'"], set()),
    (["'a", "b=c'", "by", "host"], set()),
    # The "=" is outside the quotes.
    (["by", "a='b'"], set()),
    (["by", "'a'=b"], set()),
    (["by", "'host'", "fillvalu='x'"], set()),
    (["by", "host", "c=d"], set()),
    (["by", "host"], set()),
    ([], set()),
    (None, set()),
    ("by 'a=b'", set()),
    (["by", "'a=b'", 5], set()),
])
def test_single_quoted_equals_args_are_the_quoted_texts_that_hold_an_equals_sign(args, expected):
    assert single_quoted_equals_args(args) == expected


_SDK_NAMES = ["logging_configuration", "logging_level", "show_configuration"]


@pytest.mark.parametrize("name,value", [
    ("'a", "b'"),
    ("'" + "a" * 300, "b'"),
    ("'a", "\u0661" * 300 + "'"),
    ("'\u65e5\u672c", "\ud800'"),
    ("'a{0}", "{b}'"),
    ("'maxbucket", "x" * 300 + "'"),
    ("'show_configuratio", "x" * 300 + "'"),
    ("'logging_configuration", "x" * 300 + "'"),
    ("'end", "x" * 300 + "'"),
    ("b" * 300, "c'"),
], ids=["plain", "long", "arabic-digits", "surrogate", "braces", "misspelt-long",
        "sdk-misspelt", "longest-option", "option", "long-middle-piece"])
@pytest.mark.parametrize("count", [1, 30])
def test_a_single_quoted_refusal_fits_what_splunkd_shows_and_ends_with_its_advice(
        name, value, count):
    text = refused_options_message([("single", name, value)] * count, VALID_OPTIONS, _SDK_NAMES)
    assert len(text.encode("utf-8")) <= 255, (len(text.encode("utf-8")), text)
    assert text.startswith("Unrecognized option"), text
    assert text.endswith(" option.") or text.endswith('Use double quotes: by "Cost Center".') \
        or re.search(r'Use double quotes: by "[^"]*"\.$', text), text
    assert bool(re.search(r" and \d+ more\.", text)) == (count > 1), text


def test_a_single_quoted_refusal_suggests_an_option_only_for_the_text_that_opens_the_quote():
    advice = ' Single quotes do not group a name. Use double quotes: by "%s".'
    assert refused_options_message([("single", "'maxbucket", "10'")], VALID_OPTIONS) == (
        "Unrecognized option: 'maxbucket=10' (did you mean maxbuckets?)."
        + advice % "maxbucket=10")
    # "xspan" without its first letter is an option's name: no quote to drop there.
    assert refused_options_message([("single", "xspan", "1'")], VALID_OPTIONS) == (
        "Unrecognized option: xspan=1'." + advice % "Cost Center")


@pytest.mark.parametrize("option", ["end", "record", "logging_level"])
def test_a_single_quoted_name_that_starts_like_an_option_is_told_to_rename(option):
    text = refused_options_message([("single", "'" + option, "x'")], VALID_OPTIONS, _SDK_NAMES)
    assert text.endswith(
        " To group by a field of that name, rename it before this command: "
        "in double quotes too it is read as the %s= option." % option), text
    assert "Use double quotes" not in text, text


def test_a_single_quoted_refusal_names_as_many_as_fit():
    refused = [("single", "'a%d" % n, "1'") for n in range(40)]
    text = refused_options_message(refused, VALID_OPTIONS)
    assert text.startswith("Unrecognized options: 'a0=1', 'a1=1', "), text
    assert re.search(r" and \d+ more\. Single quotes do not group a name\. "
                     r'Use double quotes: by "a0=1"\.$', text), text


def test_the_advice_never_quotes_a_later_name_that_reads_as_an_option():
    text = refused_options_message(
        [("single", "c", "d'"), ("single", "'end", "x'")], VALID_OPTIONS)
    assert 'by "end=x"' not in text and 'by "Cost Center"' in text, text


def test_an_unknown_option_beside_a_single_quoted_name_keeps_the_list():
    text = refused_options_message(
        [("single", "'a", "b'"), ("unknown", "zzz", "1")], VALID_OPTIONS)
    assert text == ("Unrecognized options: 'a=b', zzz=1. fillcontinuous takes these options: "
                    + ", ".join(VALID_OPTIONS) + ".")


def test_single_quoted_equals_args_reads_many_names_never_closed_in_linear_time():
    # Every opening quote used to be looked for to the end of the list, which
    # took seconds of CPU for 20,000 names.
    args = ["by"] + ["'a=b"] * 20000
    started = time.process_time()
    assert single_quoted_equals_args(args) == {"'a=b"}
    assert time.process_time() - started < 2.0


def test_split_field_token_trims_a_long_run_of_spaces_in_linear_time():
    # splunkd splits arguments at ASCII spaces but not at a non-breaking one, so
    # one argument can start with a long run of them. Trimming that with
    # pop(0) took over five seconds for 300,000; the scan is meant to be linear.
    # CPU time, because by the clock the wait for a core counted too (#418).
    import time
    started = time.process_time()
    assert split_field_token("\u00a0" * 300000 + "a") == ["a"]
    assert split_field_token("a" + "\u00a0" * 300000 + ",b") == ["a", "b"]
    assert time.process_time() - started < 2.0


@pytest.mark.parametrize("raw", [
    None, 5, "", '"', '""""', "\\", '"\\', "\ud800", '"\ud800,x"', "a" * 100000,
    '"' + "," * 50000, "\x00,\x00", "\u2028,\u00a0", ('"a",' * 20000),
])
def test_the_quote_scanner_never_raises_on_hostile_text(raw):
    assert isinstance(split_field_token(raw), list)
    assert isinstance(unquoted(raw), str)
    bare_field_tokens([raw], [raw], [raw])    # must not raise either


# ---------------------------------------------------------------------------
# Rows off the span's grid (item 321)
# ---------------------------------------------------------------------------

def _offgrid(times, span, utc_offset=None):
    from fillcontinuous_core import off_grid_gaps
    return off_grid_gaps(times, span, utc_offset)


def test_fill_reports_rows_that_are_not_a_whole_span_apart_and_changes_no_row():
    rows = [{"_time": "0", "host": "a", "count": "1"},
            {"_time": "5400", "host": "a", "count": "1"}]
    result = fill(rows, ["host"], span=HOUR)
    assert [(r["_time"], r["count"]) for r in result.records] == [
        ("0", "1"), ("3600", "0"), ("5400", "1")]
    assert result.off_grid_count == 1
    assert result.off_grid_pair == (0.0, 5400.0)


def test_fill_reports_every_gap_shorter_than_a_span_and_names_the_first_pair():
    rows = [{"_time": str(t), "host": "a"} for t in (0, 1800, 3600)]
    result = fill(rows, ["host"], span=HOUR)
    assert result.off_grid_count == 2
    assert result.off_grid_pair == (0.0, 1800.0)
    hourly = [{"_time": str(t * 3600), "host": "a"} for t in range(4)]
    assert fill(hourly, ["host"], span=DAY).off_grid_count == 3


def test_fill_reports_unbinned_events_at_their_inferred_span():
    seconds = [1767240709, 1767246123, 1767250001, 1767253977, 1767262550, 1767270911]
    rows = [{"_time": str(t), "host": "a"} for t in seconds]
    result = fill(rows, ["host"])
    assert result.span > 0
    assert result.off_grid_count >= 1
    assert result.off_grid_pair is not None


def test_a_filled_example_with_missing_buckets_is_not_off_the_grid():
    sparse = [{"_time": str(t), "host": "a"} for t in (0, 7200)]
    assert fill(sparse, ["host"], span=HOUR).off_grid_count == 0
    # A finer span than the bin cannot be told from missing buckets.
    hourly = [{"_time": str(t * 3600), "host": "a"} for t in (0, 1, 3)]
    assert fill(hourly, ["host"], span=1800).off_grid_count == 0


def test_off_grid_is_empty_for_no_rows_one_row_passthrough_and_shared_times():
    assert fill([], ["host"], span=HOUR).off_grid_count == 0
    assert fill([{"_time": "5", "host": "a"}], ["host"], span=HOUR).off_grid_count == 0
    assert fill([{"host": "a"}, {"_time": "x", "host": "b"}], ["host"],
                span=HOUR).off_grid_count == 0
    same = [{"_time": str(t), "host": h} for t in (0, 3600, 7200) for h in "abc"]
    result = fill(same, ["host"], span=HOUR)
    assert (result.off_grid_count, result.off_grid_pair) == (0, None)


def test_a_bucket_limit_error_comes_before_any_off_grid_report():
    rows = [{"_time": "0", "host": "a"}, {"_time": "5400000", "host": "a"}]
    with pytest.raises(FillContinuousError):
        fill(rows, ["host"], span=HOUR, max_buckets=10)


def test_sub_second_rows_rounded_the_way_splunk_writes_them_are_on_the_grid():
    import random
    rng = random.Random(321)
    base = 1767225600
    for span, digits in ((0.001, 3), (0.01, 2), (0.1, 1), (0.5, 1)):
        for _ in range(2000):
            first = round(base + rng.randrange(0, 10 ** 6) * span, digits)
            second = round(first + rng.randrange(1, 50) * span, digits)
            assert _offgrid([first, second], span) == (0, None), (span, first, second)
    ms = [1767225600.119 + i * 0.001 for i in range(9)]
    assert _offgrid([round(t, 3) for t in ms], 0.001) == (0, None)


def test_london_days_across_the_clock_changes_are_on_the_grid_with_and_without_the_zone():
    london = _zone_offset("Europe/London")
    for month, days in (("oct", range(22, 29)), ("mar", range(27, 32))):
        midnights = [LONDON[(month, d)] for d in days]
        assert _offgrid(midnights, DAY, london) == (0, None)
        assert _offgrid(midnights, DAY) == (0, None)
    assert _offgrid([LONDON[("oct", 22)], LONDON[("oct", 28)]], DAY, london) == (0, None)


def test_a_week_across_the_change_and_utc_days_read_in_london_are_on_the_grid():
    zoneinfo = pytest.importorskip("zoneinfo")
    from datetime import datetime
    london = _zone_offset("Europe/London")
    zone = zoneinfo.ZoneInfo("Europe/London")
    mondays = [int(datetime(2026, 10, d, tzinfo=zone).timestamp()) for d in (19, 26)]
    assert mondays[1] - mondays[0] == WEEK + HOUR
    assert _offgrid(mondays, WEEK, london) == (0, None)
    assert _offgrid(mondays, WEEK) == (0, None)
    utc_days = [1792713600 + i * 86400 for i in range(7)]       # 23 Oct 2026 UTC on
    assert _offgrid(utc_days, DAY, london) == (0, None)


def test_a_23_hour_gap_at_one_day_is_off_the_grid_only_where_the_zone_has_no_change():
    tokyo = _zone_offset("Asia/Tokyo")
    pair = [1767225600, 1767225600 + 23 * 3600]
    assert _offgrid(pair, DAY, tokyo) == (1, (pair[0], pair[1]))
    assert _offgrid(pair, DAY) == (0, None)          # the clock-shift allowance covers it
    assert _offgrid(pair, DAY, lambda moment: 0)[0] == 1


def test_a_span_that_is_not_whole_days_ignores_the_zone_and_the_clock_shift_rule_is_for_days():
    london = _zone_offset("Europe/London")
    pair = [0, 36 * 3600 + 3600]
    assert _offgrid(pair, 36 * HOUR, london)[0] == 0      # within the clock-shift allowance
    assert _offgrid([0, 36 * 3600 + 3 * 3600], 36 * HOUR, london)[0] == 1
    assert _offgrid([0, 5400], 3600, london)[0] == 1


def test_off_grid_gaps_falls_back_to_fixed_seconds_when_the_zone_cannot_answer():
    def broken(moment):
        raise OverflowError("no such time")
    assert _offgrid([0, 86400 * 3], DAY, broken) == (0, None)
    assert _offgrid([0, 86400 * 3], DAY, lambda moment: None) == (0, None)
    assert _offgrid([0, 3 * 3600 + 86400], DAY, broken)[0] == 1


def test_off_grid_gaps_never_raises_on_odd_but_finite_input():
    assert _offgrid([], HOUR) == (0, None)
    assert _offgrid([5], HOUR) == (0, None)
    assert _offgrid([5, 5, 5], HOUR) == (0, None)
    assert _offgrid([0, 1e300], 1e-300)[0] in (0, 1)
    assert _offgrid([0, 1e-300], 3600)[0] in (0, 1)
    assert _offgrid([-1e15, 1e15], 1e15)[0] == 0


@pytest.mark.parametrize("span,text", [
    (3600, "1h"), (5400, "90m"), (86400, "1d"), (604800, "1w"), (172800, "2d"),
    (60, "1m"), (1, "1s"), (2156, "2156s"), (2156.0, "2156s"), (0.001, "1ms"),
    (0.25, "250ms"), (0.5, "500ms"), (0.1, "100ms"),
    (0.0004, "400us"), (0.000001, "1us"), (0.0001, "100us"), (0.0015, "1500us"),
    (2156.123457, "2156123457us"), (0.000250, "250us"), (1.000001, "1000001us"),
])
def test_span_text_is_the_span_as_bin_reads_it(span, text):
    from fillcontinuous_core import span_text
    assert span_text(span) == text


def test_span_text_never_gives_a_bare_fraction_and_stays_short_for_a_huge_span():
    from fillcontinuous_core import span_text
    for span in (0.0004, 1.5, 0.0015, 1e15, 1e300, 123456.789):
        text = span_text(span)
        assert len(text) <= 43, text            # shown() cuts at 40 and adds "..."
        if span < 1e15:
            assert re.search(r"[a-z]$", text), text
    assert span_text(1.5) == "1500ms"


def test_span_text_keeps_decimal_seconds_for_a_span_that_is_not_a_whole_microsecond():
    from fillcontinuous_core import span_text
    # Finer than bin's finest unit, or off by a fraction of a microsecond: there is
    # no integer-plus-timescale form that is the same span.
    assert span_text(0.0000004) == "4e-07s"
    assert span_text(2156.1234574) == "2156.123457s"
    assert span_text(1e-9).endswith("s") and not span_text(1e-9).endswith("us")
    assert not span_text(0.0000004).endswith("us")
    assert not span_text(2156.1234574).endswith("us")


def test_off_grid_message_is_under_256_characters_and_ends_with_the_advice():
    from fillcontinuous_core import off_grid_message, span_text
    worst = off_grid_message((1767225600.123456, 1767231000.654321), 10 ** 6, 1e15, True)
    assert len(worst) < 256, (len(worst), worst)
    text = off_grid_message((1767225600, 1767231000), 1, 3600, False)
    assert "1767225600" in text and "1767231000" in text and "span=1h" in text
    assert "(inferred)" not in text
    assert text.endswith("Run bin _time span=1h before stats, or match the span to the bin."), text
    assert "bin _time span=%s" % span_text(3600) in text
    inferred = off_grid_message((0, 1), 2, 2156, True)
    assert "span=2156s (inferred)" in inferred
    assert "{" not in text and "%" not in text


def test_off_grid_message_stays_under_256_with_hostile_numbers_and_keeps_the_advice_last():
    from fillcontinuous_core import off_grid_message
    for span in (1e300, 123456.789, 0.0004, 2156.123457, 0.0015, 1e10 + 0.5, 4e-07):
        for pair in ((1e300, 2e300), (-1e300, 1e300), (0.1234567891, 99999.1234567891),
                     (1767225600.123456, 1767231000.654321)):
            for inferred in (True, False):
                text = off_grid_message(pair, 10 ** 12, span, inferred)
                assert len(text) < 256, (len(text), text)
                assert text.endswith(("to the bin.", " here.")), text


@pytest.mark.parametrize("span, has", [
    (3600, True), (2156, True), (1, True), (0.25, True), (0.002, True),
    (0.0001, True), (0.0004, True), (0.000001, True), (0.5, True),
    # Seen giving no rows on the dev Splunk: a part of a second that does not
    # divide one, 1000ms, and a fraction over a second.
    (0.0015, False), (0.003, False), (1.5, False), (2156.123457, False),
    (1.000001, False), (0.0000004, False), (0, False), (-1, False),
    (float("inf"), False), (float("nan"), False),
])
def test_bin_has_span_only_for_the_widths_bin_bins(span, has):
    from fillcontinuous_core import _bin_has_span
    assert _bin_has_span(span) is has


@pytest.mark.parametrize("span, written, near", [
    # Under a second: the next wider width that divides a second, in whole
    # milliseconds from 1ms up and whole microseconds below it.
    (0.0015, "1500us", "2ms"), (0.003, "3ms", "4ms"), (0.0010000001, "0.001s", "2ms"),
    (0.6, "600ms", "1s"), (0.999999, "999999us", "1s"), (0.0003, "300us", "320us"),
    (0.000003, "3us", "4us"), (0.000999, "999us", "1ms"), (0.0000004, "4e-07s", "1us"),
    # Over a second: the nearest whole second, halves going up.
    (2156.123457, "2156123457us", "2156s"), (1.5, "1500ms", "2s"), (2.5, "2500ms", "3s"),
    (1.000001, "1000001us", "1s"), (3599.6, "3599600ms", "1h"),
])
def test_off_grid_message_names_the_nearest_span_bin_runs(span, written, near):
    # bin refuses these as invalid, so "Run bin _time span=1500us" would be
    # advice that fails. The span in the search has no bin to
    # match, so the advice names the new one for both places.
    from fillcontinuous_core import _bin_has_span, off_grid_message, parse_span
    text = off_grid_message((1767225600.123456, 1767231000.654321), 2, span, True)
    assert "span=%s" % written in text, text
    assert "(inferred) apart" in text, text
    assert text.endswith(
        "Run bin _time span=%s before stats; use span=%s here." % (near, near)), text
    assert _bin_has_span(parse_span(near))
    assert len(text) < 256, (len(text), text)


def test_every_sub_second_span_is_advised_a_width_that_is_no_narrower_and_binned():
    from fillcontinuous_core import _bin_has_span, _nearest_bin_span
    for microseconds in list(range(1, 3000)) + list(range(3000, 1000000, 997)) + [999999]:
        span = microseconds / 1e6
        near = _nearest_bin_span(span)
        assert _bin_has_span(near), (span, near)
        assert near >= span * (1 - 1e-9), (span, near)


@pytest.mark.parametrize("span", [0, -1.5, float("inf"), float("-inf"), float("nan")])
def test_a_value_with_no_nearest_span_keeps_the_general_advice(span):
    from fillcontinuous_core import _nearest_bin_span, _off_grid_advice
    assert _nearest_bin_span(span) is None
    assert _off_grid_advice(span, "x") == (
        "Bin _time before stats to whole seconds or a span dividing 1s; match the span to it.")


def test_the_longest_named_span_still_fits_under_256_characters():
    # A hostile gap: both times and the span in the search are cut, and the span
    # to run, which is copied and so never cut, is 17 characters.
    from fillcontinuous_core import off_grid_message
    text = off_grid_message((1e300, 2e300), 10 ** 12, 1e15 + 0.5, True)
    assert len(text) < 256, (len(text), text)
    assert text.endswith("Run bin _time span=1000000000000001s before stats; "
                         "use span=1000000000000001s here."), text


def test_off_grid_message_still_names_the_bin_span_when_bin_has_it():
    from fillcontinuous_core import off_grid_message
    text = off_grid_message((1767225600.0001, 1767225600.00035), 1, 0.0004, True)
    assert text.endswith("Run bin _time span=400us before stats, or match the span to the bin.")


def test_a_hostile_number_cut_to_fit_is_marked_as_cut_and_the_inferred_note_stays_whole():
    # A 301-digit _time cut bare read as the 12-digit 100000000000, another time.
    from fillcontinuous_core import off_grid_message
    text = off_grid_message((1e300, 2e300), 3, 1e300, True)
    assert len(text) < 256, (len(text), text)
    assert "_time 100000000000000... and 200000000000000... are" in text, text
    assert "(inferred) apart," in text, text
    assert all(part.endswith("...") for part in
               (text.split("span=")[1].split(" ")[0], text.split("span=")[2].split(" ")[0])), text


# ---------------------------------------------------------------------------
# Real rows on a day whose midnight was skipped, and a midnight that happens
# twice (item 378)
# ---------------------------------------------------------------------------

# The labels `bin _time span=1d` gave on the dev Splunk. Cairo's clocks go
# forward at midnight on 24 April 2026 and Santiago's on 6 September, so those
# days start at 01:00; the Azores have two midnights on 25 October.
CAIRO = {23: 1776895200, 24: 1776981600, 25: 1777064400, 26: 1777150800,
         27: 1777237200, 28: 1777323600}
SANTIAGO = {5: 1788580800, 6: 1788667200, 7: 1788750000, 8: 1788836400,
            9: 1788922800}
AZORES_OCT = {24: 1792800000, 25: 1792890000, 26: 1792976400}


@pytest.mark.parametrize("zone,days,real", [
    ("Africa/Cairo", CAIRO, (24, 27)),
    ("Africa/Cairo", CAIRO, (23, 24, 27)),
    ("America/Santiago", SANTIAGO, (5, 6, 9)),
    ("Atlantic/Azores", AZORES_OCT, (24, 26)),
])
def test_filled_days_between_real_rows_sit_where_bin_puts_them(zone, days, real):
    offset = _zone_offset(zone)
    rows = [days[d] for d in real]
    grid = build_grid(rows, DAY, utc_offset=offset)
    assert grid == [days[d] for d in range(real[0], real[-1] + 1)]
    assert _offgrid(rows, DAY, offset) == (0, None)


def test_end_from_a_row_on_the_short_day_adds_midnights():
    cairo = _zone_offset("Africa/Cairo")
    grid = build_grid([CAIRO[23], CAIRO[24]], DAY, range_end=CAIRO[28], utc_offset=cairo)
    assert grid == [CAIRO[d] for d in (23, 24, 25, 26, 27)]


def test_start_from_a_first_row_on_the_short_day_adds_midnights():
    cairo = _zone_offset("Africa/Cairo")
    grid = build_grid([CAIRO[24]], DAY, range_start=CAIRO[23] - DAY, utc_offset=cairo)
    assert grid == [CAIRO[23] - DAY, CAIRO[23], CAIRO[24]]


def test_a_missing_short_day_is_filled_at_the_moment_of_the_change():
    cairo = _zone_offset("Africa/Cairo")
    grid = build_grid([CAIRO[23], CAIRO[25]], DAY, utc_offset=cairo)
    assert grid == [CAIRO[23], CAIRO[24], CAIRO[25]]


def test_a_start_inside_the_repeated_hour_adds_no_day_before_it():
    # 00:00 of 25 October happens at 1792886400 and again at 1792890000, which
    # is where the day is labelled. A start between them is before that label,
    # so the day is added, but not 24 October: timechart starts at the 25th.
    azores = _zone_offset("Atlantic/Azores")
    grid = build_grid([AZORES_OCT[26]], DAY, range_start=1792888200, utc_offset=azores)
    assert grid == [AZORES_OCT[25], AZORES_OCT[26]]


def test_a_span_left_out_around_a_skipped_midnight_fills_the_same_days():
    cairo = _zone_offset("Africa/Cairo")
    rows = _day_rows(CAIRO[d] for d in (23, 24, 27))
    left_out = fill(rows, ["host"], utc_offset=cairo)
    given = fill(rows, ["host"], span=DAY, utc_offset=cairo)
    assert left_out.span == DAY
    assert _filled(left_out) == _filled(given)
    assert [int(float(r["_time"])) for r in left_out.records] == [
        CAIRO[d] for d in (23, 24, 25, 26, 27)]
    assert left_out.off_grid_count == 0


def test_weekly_rows_from_the_short_day_are_filled_on_midnight():
    zoneinfo = pytest.importorskip("zoneinfo")
    from datetime import datetime
    cairo = _zone_offset("Africa/Cairo")
    zone = zoneinfo.ZoneInfo("Africa/Cairo")
    later = [int(datetime(2026, 5, d, tzinfo=zone).timestamp()) for d in (1, 8, 15, 22)]
    grid = build_grid([CAIRO[24], later[-1]], WEEK, utc_offset=cairo)
    assert grid == [CAIRO[24]] + later


def test_new_york_days_read_in_santiago_keep_fixed_steps():
    # The 6 September row is the very moment of Santiago's change, so alone it
    # reads as a Santiago day; the 9 September one shows the rows are not.
    santiago = _zone_offset("America/Santiago")
    new_york = [SANTIAGO[5] + i * DAY for i in range(5)]
    grid = build_grid([new_york[0], new_york[1], new_york[4]], DAY, utc_offset=santiago)
    assert grid == new_york


def _daily_at_one(zone_name, month, days):
    zoneinfo = pytest.importorskip("zoneinfo")
    from datetime import datetime
    zone = zoneinfo.ZoneInfo(zone_name)
    return [int(datetime(2026, month, d, 1, tzinfo=zone).timestamp()) for d in days]


@pytest.mark.parametrize("zone,month,short", [
    ("Africa/Cairo", 4, 24), ("America/Santiago", 9, 6),
])
def test_rows_kept_at_one_in_the_morning_stay_there_around_a_skipped_midnight(
        zone, month, short):
    # A report that runs at 01:00 has a row on the very moment of the change.
    # It is no midnight: the other rows are at 01:00 too.
    offset = _zone_offset(zone)
    days = _daily_at_one(zone, month, range(short - 4, short + 6))
    wrong = []
    for count in (2, 3, 4):
        for pick in itertools.combinations(range(1, 9), count):
            rows = [days[i] for i in pick]
            for start, end, low, high in ((None, None, pick[0], pick[-1]),
                                          (days[0], days[-1], 0, len(days) - 2)):
                grid = build_grid(rows, DAY, range_start=start, range_end=end,
                                  utc_offset=offset)
                if grid != days[low:high + 1]:
                    wrong.append((pick, start, end, grid))
            if _offgrid(rows, DAY, offset) != (0, None):
                wrong.append((pick, "off grid"))
    assert not wrong, "%d wrong, first: %r" % (len(wrong), wrong[0])
    # 23 hours apart in seconds, a day on the clock.
    assert infer_span(days[3:5], offset) == DAY


def test_one_row_at_another_hour_does_not_stop_the_short_day_reading_as_midnight():
    cairo = _zone_offset("Africa/Cairo")
    stray = _daily_at_one("Africa/Cairo", 4, [20])
    rows = stray + [CAIRO[23], CAIRO[24], CAIRO[27]]
    grid = build_grid(rows, DAY, utc_offset=cairo)
    assert grid[-5:] == [CAIRO[d] for d in (23, 24, 25, 26, 27)]


def _bin_day_labels(zone_name):
    """date -> the label `bin span=1d` gives that day, without the core.

    The second midnight where there are two; where there is none, the moment
    of the change, which is what zoneinfo's fold=0 gives for a skipped time.
    """
    zoneinfo = pytest.importorskip("zoneinfo")
    from datetime import datetime
    zone = zoneinfo.ZoneInfo(zone_name)

    def label(day):
        midnight = datetime(day.year, day.month, day.day)
        moments = [int(midnight.replace(tzinfo=zone, fold=fold).timestamp())
                   for fold in (0, 1)]
        real = [m for m in moments
                if datetime.fromtimestamp(m, zone).replace(tzinfo=None) == midnight]
        return max(real) if real else moments[0]
    return label


@pytest.mark.parametrize("zone", [
    "Africa/Cairo", "America/Santiago", "Atlantic/Azores", "Asia/Beirut",
    "Europe/London", "America/Nuuk",
])
def test_every_pick_of_days_around_a_change_fills_to_the_days_bin_labels(zone):
    from datetime import date, timedelta
    offset = _zone_offset(zone)
    label = _bin_day_labels(zone)
    year = [date(2026, 1, 1) + timedelta(days=i) for i in range(365)]
    changes = [d for d in year if label(d + timedelta(days=1)) - label(d) != DAY]
    assert changes, "no clock change found: the sweep would test nothing"

    wrong = []
    for change in changes:
        days = [label(change + timedelta(days=i)) for i in range(-4, 6)]
        for count in (1, 2, 3):
            # Positions in `days`, keeping two clear at each end for start/end.
            for pick in itertools.combinations(range(2, 8), count):
                rows = [days[i] for i in pick]
                cases = (
                    (None, None, pick[0], pick[-1]),
                    (days[0], None, 0, pick[-1]),
                    (None, days[-1], pick[0], len(days) - 2),
                    (days[1] + 7200, days[-2] + 1, 1, len(days) - 2),
                )
                for start, end, low, high in cases:
                    grid = build_grid(rows, DAY, range_start=start, range_end=end,
                                      utc_offset=offset)
                    if grid != days[low:high + 1]:
                        wrong.append((rows, start, end, grid))
                if _offgrid(rows, DAY, offset) != (0, None):
                    wrong.append((rows, "off grid"))
    assert not wrong, "%d wrong, first: %r" % (len(wrong), wrong[0])


# ---------------------------------------------------------------------------
# An absurd _time is refused before any stepping (item 381)
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _time_limit(seconds=5):
    """Fail instead of hanging: the loops these cases reached never ended.

    The limit is CPU time, which such a loop uses up just the same. By the
    clock, a busy host that keeps the test waiting for a core turned it red.
    """
    if not hasattr(signal, "SIGPROF"):
        pytest.skip("no SIGPROF to stop a loop that never ends")

    def expired(signum, frame):
        pytest.fail("still running after %s s of CPU time" % seconds)

    previous = signal.signal(signal.SIGPROF, expired)
    signal.setitimer(signal.ITIMER_PROF, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
        signal.signal(signal.SIGPROF, previous)


def _search_zone(name):
    return None if name is None else parse_splunk_tz(_captured_tz(name))


# Each case's rows and bounds, and the times its refusal names (an edge an option
# set carries the option's name; one outside years 1 to 9999 has no date).
_ABSURD = {
    "rows-far-below": ([-1e300, 0], {}, "-1e300 to 0 (1970-01-01 00:00:00 UTC)"),
    "rows-far-above": ([0, 1e300], {}, "0 (1970-01-01 00:00:00 UTC) to 1e300"),
    "rows-inf-apart": ([-1.7e308, 1.7e308], {}, "-1.7e308 to 1.7e308"),
    "end-far-past-a-huge-row": ([1.7e308], {"range_end": 1.75e308}, "1.7e308 to end=1.75e308"),
    "end-past-a-huge-row": ([1e300], {"range_end": 1.1e300}, "1e300 to end=1.1e300"),
    "end-inf-past-the-last-row": ([-1.7e308], {"range_end": 1.7e308}, "-1.7e308 to end=1.7e308"),
    "end-far-past-an-ordinary-row": ([0], {"range_end": 1e300},
                                     "0 (1970-01-01 00:00:00 UTC) to end=1e300"),
    "start-inf-before-the-first-row": ([1.7e308], {"range_start": -1.7e308},
                                       "start=-1.7e308 to 1.7e308"),
}


@pytest.mark.parametrize("zone", [None, "utc", "london"])
@pytest.mark.parametrize("case", sorted(_ABSURD))
def test_an_absurd_time_is_refused_as_too_many_buckets(case, zone):
    times, bounds, named = _ABSURD[case]
    rows = [{"_time": repr(float(t)), "host": "a"} for t in times]
    with _time_limit():
        text = _refusal(lambda: fill(rows, ["host"], span=DAY,
                                     utc_offset=_search_zone(zone), **bounds))
    assert text == ("Filling this range at span=86400 would need more than 100000 time buckets "
                    "from %s. Widen the span or narrow the time range." % named)
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT


@pytest.mark.parametrize("span", ["1us", "1" + "0" * 302 + "w"],
                         ids=["smallest", "largest"])
def test_rows_inf_apart_are_refused_at_the_smallest_and_largest_span(span):
    with _time_limit():
        text = _refusal(build_grid, [-1.7e308, 1.7e308], parse_span(span), None, None,
                        DEFAULT_MAX_BUCKETS, _search_zone("utc"))
    assert "more than 100000 time buckets" in text


def test_an_absurd_time_beside_daily_rows_is_refused_with_the_inferred_wording():
    rows = [{"_time": t} for t in (-1.7e308, 0, DAY, 2 * DAY)]
    with _time_limit():
        text = _refusal(lambda: fill(rows, [], utc_offset=_search_zone("utc")))
    assert text == (
        "fillcontinuous inferred span=1d from the gaps between rows, which needs more than "
        "100000 time buckets from -1.7e308 to 172800 (1970-01-03 00:00:00 UTC). "
        "Give a wider span= or narrow the time range.")


@pytest.mark.parametrize("zone", [None, "utc", "london"])
@pytest.mark.parametrize("times", [[-1.7e308, 1.7e308], [1.7e308, -1.7e308, 0]])
def test_off_grid_gaps_raises_nothing_on_times_inf_apart(times, zone):
    with _time_limit():
        count, pair = off_grid_gaps(times, DAY, _search_zone(zone))
    assert count >= 0 and (pair is None) == (count == 0)


@pytest.mark.parametrize("zone", [None, "utc", "london"])
def test_many_huge_times_each_under_the_limit_apart_are_refused_at_once(zone):
    # Neighbouring floats near 4e25 are 99,420 days apart with none between them:
    # each gap was walked for nothing, about 0.07 s a row, and never refused.
    step = 2.0 ** 33
    times = [2.0 ** 85 + n * step for n in range(5000)]
    assert len(set(times)) == 5000 and step / DAY < DEFAULT_MAX_BUCKETS
    with _time_limit():
        text = _refusal(build_grid, times, DAY, None, None, DEFAULT_MAX_BUCKETS,
                        _search_zone(zone))
    # The two edges are 5000 * 2**33 apart, below the six digits shown.
    assert text == ("Filling this range at span=86400 would need more than 100000 time buckets "
                    "from 3.86856e25 to 3.86856e25. Widen the span or narrow the time range."), text


def test_rows_26_hours_apart_still_count_as_one_day_bucket_each():
    # Without a zone, a gap within two hours of a day holds no bucket: 100 of
    # these rows are 100 buckets although they span 107 days.
    rows = [n * 26 * 3600 for n in range(100)]
    assert build_grid(rows, DAY, max_buckets=100) == rows
    _refusal(build_grid, rows, DAY, None, None, 99)


@pytest.mark.parametrize("zone", [None, "utc"])
def test_a_range_of_exactly_maxbuckets_still_fills(zone):
    offset = _search_zone(zone)
    with _time_limit():
        assert len(build_grid([0, 9 * DAY], DAY, max_buckets=10, utc_offset=offset)) == 10
        assert len(build_grid([0], DAY, range_end=10 * DAY, max_buckets=10,
                              utc_offset=offset)) == 10
        for times, end in (([0, 10 * DAY], None), ([0], 10 * DAY + 1)):
            _refusal(build_grid, times, DAY, None, end, 10, offset)


def test_exactly_maxbuckets_across_the_clocks_going_back_still_fills():
    # The window ends an hour more than four 86400 s days after the last row:
    # over maxbuckets when measured in seconds, four local days all the same.
    london = _zone_offset("Europe/London")
    days = [LONDON[("oct", d)] for d in (24, 25, 26, 27)]
    with _time_limit():
        assert build_grid(days[:1], DAY, range_end=LONDON[("oct", 28)],
                          max_buckets=4, utc_offset=london) == days
        assert build_grid([days[0], days[-1]], DAY, max_buckets=4,
                          utc_offset=london) == days


# The bucket-limit refusal names the earliest and latest time it measured (item
# 402), so a row with an absurd _time is found from the message alone.

_ADVICE_GIVEN = "Widen the span or narrow the time range."
_ADVICE_GIVEN_LOWERED = ("Widen the span, narrow the time range, or raise maxbuckets "
                         "(up to 100000).")


def test_the_refusal_names_the_earliest_and_latest_time_of_the_rows():
    text = _refusal(build_grid, [0, 1e300], DAY)
    assert text == (
        "Filling this range at span=86400 would need more than 100000 time buckets "
        "from 0 (1970-01-01 00:00:00 UTC) to 1e300. Widen the span or narrow the time range."), text


def test_the_refusal_names_the_time_through_fill_too():
    rows = [{"_time": "0", "host": "a"}, {"_time": "1e300", "host": "a"}]
    text = _refusal(lambda: fill(rows, ["host"], span=DAY))
    assert "from 0 (1970-01-01 00:00:00 UTC) to 1e300. " in text, text


def test_a_start_before_the_first_row_is_named_as_start():
    text = _refusal(build_grid, [0, 10], DAY, -1e12)
    assert " time buckets from start=-1e12 to 10 (1970-01-01 00:00:10 UTC). " in text, text
    text = _refusal(build_grid, [0, 10], 1, -1e11)
    assert "from start=-1e11 to 10 (" in text, text


def test_an_end_after_the_last_row_is_named_as_end():
    text = _refusal(build_grid, [0, 10], DAY, None, 1e300)
    assert " time buckets from 0 (1970-01-01 00:00:00 UTC) to end=1e300. " in text, text


def test_a_start_or_end_the_rows_already_pass_is_not_named():
    # Both options are given, but the rows reach further out, so the rows set the edges.
    text = _refusal(build_grid, [0, 1e300], DAY, 5, 7)
    assert "from 0 (1970-01-01 00:00:00 UTC) to 1e300. " in text, text
    assert "start=" not in text and "end=" not in text, text


def test_start_and_end_both_named_when_both_set_the_edges():
    text = _refusal(build_grid, [0, 10], DAY, -1e300, 1e300)
    assert " time buckets from start=-1e300 to end=1e300. " in text, text


def test_the_inferred_refusal_names_the_times_too():
    rows = [{"_time": str(t), "host": "a"} for t in (0, 1, 2, 10 ** 6)]
    text = _refusal(lambda: fill(rows, ["host"]))
    assert text == (
        "fillcontinuous inferred span=1s from the gaps between rows, which needs more than "
        "100000 time buckets from 0 (1970-01-01 00:00:00 UTC) to 1000000 (1970-01-12 "
        "13:46:40 UTC). Bin the rows first, for example bin _time span=1h, or give span=."), text


@pytest.mark.parametrize("moment, expected", [
    (-62135596800, "-62135596800 (0001-01-01 00:00:00 UTC)"),
    (-62135596801, "-6.21356e10"),
    (253402300799, "253402300799 (9999-12-31 23:59:59 UTC)"),
    (253402300800, "2.53402e11"),
    (0, "0 (1970-01-01 00:00:00 UTC)"),
    (-0.5, "-0.5 (1969-12-31 23:59:59 UTC)"),
    (1700000000.123456, "1700000000.123456 (2023-11-14 22:13:20 UTC)"),
    (1e300, "1e300"),
    (-1.7e308, "-1.7e308"),
    (1.7976931348623157e308, "1.79769e308"),
    (-1e12, "-1e12"),
    # The date is of the epoch as printed: rounded to six decimals first.
    (99999.9999996, "100000 (1970-01-02 03:46:40 UTC)"),
    (-0.0000004, "0 (1970-01-01 00:00:00 UTC)"),
    (1e-300, "0 (1970-01-01 00:00:00 UTC)"),
    (253402300799.9999996, "2.53402e11"),
])
def test_an_edge_time_has_its_utc_date_only_inside_years_1_to_9999(moment, expected):
    from fillcontinuous_core import edge_time_text
    assert edge_time_text(moment) == expected


def _expected_advice(span, limit, inferred):
    lowered = limit < DEFAULT_MAX_BUCKETS
    if inferred and span < 3600:
        return ("or give span=." if not lowered else
                "give span=, or raise maxbuckets (up to 100000).")
    if inferred:
        return ("Give a wider span= or narrow the time range." if not lowered else
                "Give a wider span=, narrow the time range, or raise maxbuckets (up to 100000).")
    return _ADVICE_GIVEN_LOWERED if lowered else _ADVICE_GIVEN


_SWEEP_EDGES = [0, 1e300, -1e300, 1.7976931348623157e308, -1.7976931348623157e308, 1e15,
                -62135596800.123456, 253402300799.999999, 1700000000.123456]


@pytest.mark.parametrize("span", [1e-300, 1e-6, 0.000123456789, 0.5, 3599.999, 3600.0, DAY,
                                  6.048e307, 1.7e308])
@pytest.mark.parametrize("limit", [1, 99999, DEFAULT_MAX_BUCKETS])
@pytest.mark.parametrize("inferred", [False, True])
def test_every_refusal_with_times_is_under_256_with_the_advice_last(span, limit, inferred):
    from fillcontinuous_core import too_many_buckets_message
    for earliest, latest in itertools.product(_SWEEP_EDGES, repeat=2):
        for options in ((None, None), ("start", None), (None, "end"), ("start", "end")):
            text = too_many_buckets_message(
                span, limit, inferred, earliest, latest, *options)
            where = (span, limit, inferred, earliest, latest, options, text)
            assert len(text) < _SPLUNKD_MESSAGE_LIMIT, where
            assert text.endswith(_expected_advice(span, limit, inferred)), where
            assert "{" not in text and "%" not in text, where
            if not inferred:
                # A given span always keeps both times.
                assert " time buckets from " in text and " to " in text, where


def test_the_dates_go_first_when_the_text_would_be_too_long():
    from fillcontinuous_core import too_many_buckets_message
    # An inferred span, a lowered limit, and options on both edges: with the dates
    # the text is 273 characters, so they go and the epochs stay.
    text = too_many_buckets_message(0.5, 1, True, 0, 0, "start", "end")
    assert text == (
        "fillcontinuous inferred span=500ms from the gaps between rows, which needs more "
        "than 1 time buckets from start=0 to end=0. Bin the rows first, for example bin "
        "_time span=1h, give span=, or raise maxbuckets (up to 100000)."), text
    # The same times fit with their dates when there is room.
    text = too_many_buckets_message(7200, DEFAULT_MAX_BUCKETS, True, 0, 0)
    assert " time buckets from 0 (1970-01-01 00:00:00 UTC) to 0 (1970-01-01 00:00:00 UTC). " in text, text
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text


def test_the_times_are_left_out_only_when_even_the_epochs_do_not_fit():
    from fillcontinuous_core import too_many_buckets_message
    # Two six-decimal epochs with both options on the longest inferred wording
    # (203 characters without them) do not fit; a cut epoch would read as another time.
    text = too_many_buckets_message(
        0.5, 99999, True, 1700000000.123456, 1700000000.123456, "start", "end")
    assert text == too_many_buckets_message(0.5, 99999, True), text
    assert " time buckets. Bin the rows first" in text, text
    # One fewer option and it fits again.
    text = too_many_buckets_message(
        0.5, 99999, True, 1700000000.123456, 1700000000.123456, None, "end")
    assert " time buckets from 1700000000.123456 to end=1700000000.123456. " in text, text
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text


def test_the_five_places_that_refuse_all_name_the_times():
    cases = {
        # the whole-range check before any stepping
        "early": lambda: build_grid([0, 1e300], DAY),
        # guard(): the grid grows past the limit
        "guard": lambda: build_grid([0, 10000], 1, max_buckets=100),
        # leading buckets in fixed seconds
        "leading-fixed": lambda: build_grid([0, 1], 1, range_start=-1e12),
        # leading buckets in whole local days
        "leading-wall-clock": lambda: build_grid([0, DAY], DAY, range_start=-1e12,
                                                 utc_offset=_search_zone("utc")),
        # interior gaps in whole local days
        "interior-wall-clock": lambda: build_grid([0, 400 * DAY], DAY, max_buckets=100,
                                                  utc_offset=_search_zone("utc")),
    }
    expected = {
        "early": "from 0 (1970-01-01 00:00:00 UTC) to 1e300. ",
        "guard": "from 0 (1970-01-01 00:00:00 UTC) to 10000 (1970-01-01 02:46:40 UTC). ",
        "leading-fixed": "from start=-1e12 to 1 (1970-01-01 00:00:01 UTC). ",
        "leading-wall-clock": "from start=-1e12 to 86400 (1970-01-02 00:00:00 UTC). ",
        "interior-wall-clock": "from 0 (1970-01-01 00:00:00 UTC) to 34560000 (1971-02-05 00:00:00 UTC). ",
    }
    for name, call in cases.items():
        with _time_limit():
            text = _refusal(call)
        assert expected[name] in text, (name, text)


def test_a_hostile_given_span_is_cut_at_18_characters_so_both_times_still_fit():
    from fillcontinuous_core import too_many_buckets_message
    text = too_many_buckets_message(parse_span("1" + "0" * 302 + "w"), 1, False,
                                    -1.7976931348623157e308, 1e300, "start", "end")
    assert text == (
        "Filling this range at span=604800000000000... would need more than 1 time buckets "
        "from start=-1.79769e308 to end=1e300. " + _ADVICE_GIVEN_LOWERED), text
    assert len(text) < _SPLUNKD_MESSAGE_LIMIT, text


# ---------------------------------------------------------------------------
# Spaces and empty strings survive the trip through splunkd (#415)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,cell", [
    (None, ""),
    ("", '""'),
    ("plain", "plain"),
    ("in ner", "in ner"),
    (" x", '" x"'),
    ("x ", '"x "'),
    ("\tx", '"\tx"'),
    ("x\t", '"x\t"'),
    ("\u00a0x\u00a0", '"\u00a0x\u00a0"'),
    (" ", '" "'),
    ("a,b", '"a,b"'),
    ('q"r', '"q""r"'),
    ("a\rb", '"a\rb"'),
    ("a\nb", '"a\nb"'),
    ("a\r\nb", '"a\r\nb"'),
    ("\n", '"\n"'),
    (7, "7"),
])
def test_csv_line_quotes_only_what_splunkd_would_otherwise_change(value, cell):
    # An unquoted cell loses its edge spaces in splunkd and an unquoted empty
    # one is read as absent; quoting an absent one would make it empty.
    assert csv_line([value]) == cell
    assert csv_line(["a", value, None]) == "a,%s," % cell


@pytest.mark.parametrize("text,marked", [
    ('""', '"x"'),
    ('"",a\n', '"x",a\n'),
    ('a,"",b\n', 'a,"x",b\n'),
    ('a,""\r\nb,""', 'a,"x"\r\nb,"x"'),
    ('h\n""\n', 'h\n"x"\n'),
    ('"","",""\n', '"x","x","x"\n'),
    # Beside a value that holds what looks like an empty cell.
    ('"a,"",b","",c\n', '"a,"",b","x",c\n'),
])
def test_mark_empty_values_marks_every_cell_that_is_quoted_and_empty(text, marked):
    assert mark_empty_values(text) == marked


@pytest.mark.parametrize("text", [
    "",
    "a,,b\n",
    '" "," x "\n',
    # Quotes that are part of a value, not a cell of their own.
    '"a,"""",b",c\n',
    '""""\n',
    '"a"""\n',
    '"a,"",b",c\n',
    '"q""""r","x""\n"""\n',
    'a"b,c""d\n',
])
def test_mark_empty_values_leaves_alone_text_with_no_empty_quoted_cell(text):
    assert mark_empty_values(text) is None


@pytest.mark.parametrize("value,marked_value,expected", [
    ("", "", None),          # sent as nothing: absent
    ("", "x", ""),           # sent as "": an empty string
    (" x ", " x ", " x "),
    ([], [], []),
])
def test_restore_empty_values_tells_an_empty_string_from_no_value(value, marked_value, expected):
    record = {"h": value}
    assert restore_empty_values(record, {"h": marked_value}) == {"h": expected}


def test_restore_empty_values_without_a_marked_record_reads_every_empty_cell_as_absent():
    assert restore_empty_values({"h": "", "v": "a"}, None) == {"h": None, "v": "a"}


def test_hide_nuls_leaves_text_without_one_as_it_is():
    text = "h\r\na\ufffd\ue000\r\n"
    assert hide_nuls(text) is text


def test_hide_nuls_puts_one_character_in_the_place_of_each():
    hidden = hide_nuls("\0a\0\0,\0")
    assert "\0" not in hidden
    assert hidden == "\ud800a\ud800\ud800,\ud800"


def test_restore_nuls_puts_them_back_in_names_values_and_members_in_field_order():
    record = {hide_nuls("z\0"): hide_nuls("a\0b\0"), "none": None, "empty": "",
              "m": [hide_nuls("\0"), "c", ""]}
    restored = restore_nuls(record)
    assert list(restored.items()) == [
        ("z\0", "a\0b\0"), ("none", None), ("empty", ""), ("m", ["\0", "c", ""])]


def _read_back(text):
    """``text`` (header first) read the way the command reads a chunk."""
    def parse(body):
        reader = csv.reader(io.StringIO(body))
        header = next(reader)
        return [dict(zip(header, row)) for row in reader]

    hidden = hide_nuls(text)
    marked = mark_empty_values(hidden)
    records = parse(hidden)
    marks = [None] * len(records) if marked is None else parse(marked)
    assert len(records) == len(marks)
    return [restore_nuls(restore_empty_values(r, m)) for r, m in zip(records, marks)]


def test_values_written_and_read_back_are_the_ones_that_went_in():
    generator = random.Random(415)
    alphabet = ["a", "x", " ", "\t", ",", '"', "\n", "\r", "$", "\u00a0", "\ue000", "\0"]

    def value():
        kind = generator.randrange(6)
        if kind == 0:
            return None
        if kind == 1:
            return ""
        return "".join(generator.choice(alphabet) for _ in range(generator.randrange(1, 6)))

    fields = ["f0", "f1", "f2", " g ", "n\0"]
    for _ in range(300):
        rows = [{name: value() for name in fields} for _ in range(generator.randrange(1, 5))]
        lines = [csv_line(fields)] + [csv_line([row[name] for name in fields]) for row in rows]
        text = "".join(line + "\r\n" for line in lines)
        assert _read_back(text) == rows, repr(text)


@pytest.mark.parametrize("text", [
    '"' * 5000000,
    '"' + '""' * 2500000,
    'h\n' + ',""' * 300000,
    ',"' * 2500000,
], ids=["quotes", "unterminated", "many-empty-cells", "many-openings"])
def test_mark_empty_values_on_hostile_text_is_quick(text):
    with _time_limit():
        mark_empty_values(text)


def test_csv_line_on_a_hostile_value_is_quick():
    # Sized to take a fraction of the limit on a busy host, and still far over
    # it for anything quadratic.
    with _time_limit():
        csv_line([" " * 1000000 + "x", "x" + " " * 1000000, "x" * 1000000])


def test_fill_keeps_an_empty_and_an_absent_group_value_apart():
    records = [
        {"_time": "0", "host": "", "n": "1"},
        {"_time": "0", "host": None, "n": "2"},
        {"_time": "7200", "host": "a", "n": "3"},
    ]
    result = fill(records, ["host"], span=3600)
    assert result.series_count == 3
    by_time = {}
    for record in result.records:
        by_time.setdefault(record["_time"], []).append(record.get("host", "<absent>"))
    assert by_time["3600"] == ["<absent>", "", "a"]
    assert by_time["7200"] == ["<absent>", "", "a"]


@pytest.mark.parametrize("flip", [False, True])
def test_fill_orders_empty_and_absent_series_the_same_way_in_every_bucket(flip):
    # Both sort as "", so without a tie-break each bucket kept whatever order
    # its rows happened to arrive or be synthesised in.
    first = [
        {"_time": "0", "host": "", "n": "1"},
        {"_time": "0", "host": None, "n": "2"},
    ]
    later = [
        {"_time": "7200", "host": "", "n": "3"},
        {"_time": "7200", "host": None, "n": "4"},
    ]
    if flip:
        later.reverse()
    result = fill(first + later, ["host"], span=3600)
    assert [(r["_time"], r.get("host")) for r in result.records] == [
        (moment, host) for moment in ("0", "3600", "7200") for host in (None, "")
    ]


@pytest.mark.parametrize("value", [" a ", "a ", " ", "\tb"])
def test_fill_gives_filled_rows_the_series_exact_value(value):
    records = [
        {"_time": "0", "host": value, "n": "1"},
        {"_time": "7200", "host": "other", "n": "2"},
    ]
    result = fill(records, ["host"], span=3600)
    filled = [r for r in result.records if r["_time"] == "3600"]
    assert sorted(r["host"] for r in filled) == sorted([value, "other"])


def test_fill_with_an_empty_fillvalue_leaves_no_value_on_filled_rows():
    records = [{"_time": "0", "host": "a", "n": "1"}, {"_time": "7200", "host": "a", "n": "2"}]
    result = fill(records, ["host"], span=3600, fillvalue="")
    filled = result.records[1]
    assert filled["_time"] == "3600" and "n" in filled and filled["n"] is None


def test_fill_keeps_the_spaces_of_a_fillvalue():
    records = [{"_time": "0", "host": "a", "n": "1"}, {"_time": "7200", "host": "a", "n": "2"}]
    assert fill(records, ["host"], span=3600, fillvalue=" - ").records[1]["n"] == " - "


# ---------------------------------------------------------------------------
# Calendar spans: months, quarters and years on local midnights (#435)
# ---------------------------------------------------------------------------

def _calendar_zone(name):
    """The zone function a calendar span gets, from the captured `_tz` string."""
    return parse_splunk_tz(_captured_tz(name), calendar=True)


_ZONE_NAMES = {"london": "Europe/London", "sydney": "Australia/Sydney",
               "new_york": "America/New_York", "kolkata": "Asia/Kolkata",
               "utc": "UTC"}


def _at(zone, year, month, day=1, hour=0):
    """The epoch of a local time, from the host's tz database."""
    zoneinfo = pytest.importorskip("zoneinfo")
    from datetime import datetime, timezone
    if zone == "utc":
        return int(datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp())
    try:
        tz = zoneinfo.ZoneInfo(_ZONE_NAMES[zone])
    except Exception:                       # no tz data on this host
        pytest.skip("no tz database for %s" % zone)
    return int(datetime(year, month, day, hour, tzinfo=tz).timestamp())


def _months(zone, year, month, count, step=1):
    """``count`` local midnights on the 1st, ``step`` months apart."""
    out = []
    for number in range(count):
        years, index = divmod(month - 1 + number * step, 12)
        out.append(_at(zone, year + years, index + 1))
    return out


def _calendar_fill(times, span, zone="london", hosts=None, **kwargs):
    hosts = hosts or ["a"] * len(times)
    rows = [{"_time": str(moment), "host": host, "avg": "100"}
            for moment, host in zip(times, hosts)]
    kwargs.setdefault("utc_offset", _calendar_zone(zone))
    return fill(rows, ["host"], span=parse_span(span), **kwargs)


def _times(result, host="a"):
    return [float(row["_time"]) for row in result.records if row["host"] == host]


@pytest.mark.parametrize("zone", ["london", "sydney", "new_york", "kolkata"])
def test_monthly_fill_adds_every_missing_month_at_local_midnight(zone):
    want = _months(zone, 2025, 1, 24)
    real = [want[0], want[1], want[9], want[23]]
    result = _calendar_fill(real, "1mon", zone)
    assert _times(result) == want
    assert result.off_grid_count == 0 and result.bucket_count == 24
    # The real averages are left alone; the added months carry the fill value.
    assert [row["avg"] for row in result.records] == [
        "100" if moment in real else "0" for moment in want]


def test_monthly_fill_gives_every_series_every_month():
    want = _months("london", 2025, 1, 6)
    result = _calendar_fill([want[0], want[5]], "1mon", hosts=["a", "b"])
    assert _times(result, "a") == want and _times(result, "b") == want
    assert result.filled_count == 10


@pytest.mark.parametrize("first", [1, 2, 3, 5])
@pytest.mark.parametrize("zone", ["london", "sydney"])
def test_quarters_continue_the_real_rows_own_months(zone, first):
    want = _months(zone, 2025, first, 6, step=3)
    result = _calendar_fill([want[0], want[5]], "1q", zone)
    assert _times(result) == want and result.off_grid_count == 0


@pytest.mark.parametrize("span,step", [("2mon", 2), ("3mon", 3), ("4mon", 4), ("6mon", 6),
                                       ("12mon", 12), ("2q", 6), ("4q", 12)])
def test_a_multiple_of_months_keeps_the_phase_of_the_earliest_row(span, step):
    want = _months("london", 2025, 2, 4, step=step)
    result = _calendar_fill([want[0], want[3]], span)
    assert _times(result) == want and result.off_grid_count == 0


def test_spans_in_years_begin_in_january_and_12mon_does_not():
    january = [_at("london", year, 1) for year in (2021, 2022, 2023, 2024)]
    assert _times(_calendar_fill([january[0], january[3]], "1y")) == january
    every_other = [_at("london", year, 1) for year in (2021, 2023, 2025)]
    assert _times(_calendar_fill([every_other[0], every_other[2]], "2y")) == every_other

    # The same rows in May: 12mon steps from May, 1y finds them off its grid.
    may = [_at("london", year, 5) for year in (2021, 2022, 2023)]
    assert _times(_calendar_fill([may[0], may[2]], "12mon")) == may
    yearly = _calendar_fill([may[0], may[2]], "1y")
    assert yearly.off_grid_count == 2
    assert _times(yearly) == [may[0], _at("london", 2022, 1), may[2]]


def test_a_leap_february_is_one_month_of_29_days():
    want = _months("london", 2024, 1, 4)
    rows = [{"_time": str(want[n]), "host": "a", "_span": "1"} for n in (0, 3)]
    result = fill(rows, ["host"], span=parse_span("1mon"), utc_offset=_calendar_zone("london"))
    assert _times(result) == want
    assert result.records[1]["_span"] == str(29 * 86400)
    # March has the clocks going forward: an hour short, as timechart has it.
    assert result.records[2]["_span"] == str(31 * 86400 - 3600)


@pytest.mark.parametrize("zone,real,skipped", [
    # Asuncion, 1 October 2023: the clocks go forward at midnight, so the month
    # begins at 01:00.
    ("asuncion", (1693540800, 1698807600), 1696132800),
    # Havana, 1 November 2020: midnight comes twice, and bin labels the second.
    ("havana", (1601524800, 1606798800), 1604206800),
])
def test_a_month_whose_first_midnight_is_skipped_or_repeated(zone, real, skipped):
    result = _calendar_fill(list(real), "1mon", zone)
    assert _times(result) == [real[0], skipped, real[1]]
    assert result.off_grid_count == 0


def test_start_and_end_add_the_months_that_overlap_the_range():
    months = _months("london", 2025, 1, 8)
    real = [months[3]]
    on = _calendar_fill(real, "1mon", range_start=months[1], range_end=months[6])
    # A bucket starting at end= is not added.
    assert _times(on) == months[1:6]
    off = _calendar_fill(real, "1mon", range_start=months[1] + 86400 * 20,
                         range_end=months[6] + 1)
    assert _times(off) == months[1:7]
    assert _times(_calendar_fill(real, "1mon", range_start=months[2] - 1)) == months[1:4]
    assert _times(_calendar_fill(real, "1mon", range_end=months[5])) == months[3:5]
    # Inside the first row's own month, or ending inside it: nothing to add.
    inside = _calendar_fill(real, "1mon", range_start=real[0] + 5, range_end=real[0] + 10)
    assert _times(inside) == real


def test_start_does_not_move_the_real_rows_quarters():
    want = _months("london", 2024, 11, 5, step=3)       # Nov, Feb, May, Aug, Nov
    real = [want[2], want[3]]                             # May and August 2025
    result = _calendar_fill(real, "1q", range_start=_at("london", 2025, 1, 15),
                            range_end=_at("london", 2025, 12, 1))
    # 15 January lies in the quarter begun in November; December in November's.
    assert _times(result) == want and result.off_grid_count == 0


def test_daily_rows_at_a_monthly_span_are_left_alone_and_warned_about():
    real = [_at("london", 2025, 1, day) for day in (1, 2, 3)] + [_at("london", 2025, 3, 5)]
    result = _calendar_fill(real, "1mon")
    # February is the only month with no row; January and March hold some.
    assert _times(result) == [real[0], real[1], real[2], _at("london", 2025, 2), real[3]]
    assert result.off_grid_count == 3 and result.off_grid_pair == (real[1],)
    text = off_grid_message(result.off_grid_pair, result.off_grid_count, result.span, False)
    assert text == (
        "fillcontinuous: the real row at _time %d (2025-01-02 00:00:00 UTC) does not begin "
        "a 1mon bucket in this search's time zone (3 such times), so filled rows miss it. "
        "Run bin _time span=1mon before stats, in this time zone." % real[1])


def test_a_single_off_grid_time_is_counted_once_however_many_series_share_it():
    real = [_at("london", 2025, 1), _at("london", 2025, 2, 15), _at("london", 2025, 2, 15)]
    result = _calendar_fill(real, "1mon", hosts=["a", "a", "b"])
    assert result.off_grid_count == 1
    text = off_grid_message(result.off_grid_pair, 1, result.span, False)
    assert "time zone, so filled rows miss it." in text and "such" not in text, text


def test_months_binned_in_utc_are_off_grid_in_new_york_and_do_not_move():
    real = [_at("utc", 2025, month) for month in (1, 2, 5)]
    result = _calendar_fill(real, "1mon", "new_york")
    assert result.off_grid_count == 3
    assert [moment for moment in _times(result) if moment in real] == real
    # In New York those are 31 December, 31 January and 30 April, so the months
    # held are December, January and April; February and March are missing.
    assert _times(result) == sorted(
        real + [_at("new_york", 2025, 2), _at("new_york", 2025, 3)])


def test_monthly_rows_at_a_quarterly_span_warn():
    real = _months("london", 2025, 1, 2)
    result = _calendar_fill(real, "1q")
    assert _times(result) == real and result.off_grid_count == 1


def test_a_calendar_span_without_a_time_zone_is_refused():
    for span in ("1mon", "4q", "70y"):
        text = _refusal(lambda: _calendar_fill([1767225600], span, utc_offset=None))
        assert text == (
            "fillcontinuous span=%s needs the search's time zone, and Splunk gave none it "
            "can read. For counts and sums, fill at span=1d, then add | bin _time span=%s "
            "| stats sum(count) as count by _time host" % (span, span))
        assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT


def test_a_calendar_span_with_no_timed_rows_needs_no_time_zone():
    result = fill([{"host": "a"}], ["host"], span=parse_span("1mon"))
    assert result.records == [{"host": "a"}] and result.bucket_count == 0


@pytest.mark.parametrize("times,options", [
    ([4102444800], {}),                                         # a row in 2100
    ([1767225600, 4102444800], {}),
    ([-2000000000], {}),                                        # before the data begins
    ([1767225600], {"range_start": -1000000000}),
    ([1767225600], {"range_end": 4102444800}),
], ids=["row", "last-row", "early-row", "start", "end"])
def test_a_time_outside_the_zone_data_is_refused_not_guessed(times, options):
    text = _refusal(lambda: _calendar_fill(times, "12mon", **options))
    assert text.startswith("fillcontinuous span=12mon cannot place buckets from "), text
    assert text.endswith(
        "part of that is outside the years Splunk's time zone data covers. "
        "Narrow the time range."), text
    assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)


@pytest.mark.parametrize("span,year", [("40y", 2025), ("70y", 2025), ("10y", 2050)])
def test_a_bucket_that_ends_past_the_zone_data_is_still_placed(span, year):
    # The row is inside the years London's data covers (to 2056); its bucket's
    # end is not, and only the bucket's length needs that.
    january = _at("london", year, 1)
    result = _calendar_fill([january], span)
    assert _times(result) == [january] and result.off_grid_count == 0


def test_the_length_of_a_bucket_ending_past_the_zone_data_is_counted_in_days():
    january = _at("london", 2025, 1)
    march = _at("london", 2025, 3, 5)
    rows = [{"_time": str(march), "host": "a", "_span": "1"}]
    result = fill(rows, ["host"], span=parse_span("40y"), range_end=march + 1,
                  utc_offset=_calendar_zone("london"))
    assert _times(result) == [march]
    rows.append({"_time": str(january), "host": "b", "_span": "1"})
    both = fill(rows, ["host"], span=parse_span("40y"), utc_offset=_calendar_zone("london"))
    added = [row for row in both.records if row["host"] == "a" and row["_time"] == str(january)]
    assert [row["_span"] for row in added] == [
        str(int(_at("utc", 2065, 1) - _at("utc", 2025, 1)))]


def test_a_filled_row_at_another_series_off_grid_time_has_its_months_length():
    rows = [{"_time": str(_at("london", 2025, 1)), "host": "a", "_span": "7"},
            {"_time": str(_at("london", 2025, 2, 15)), "host": "b", "_span": "7"}]
    result = fill(rows, ["host"], span=parse_span("1mon"), utc_offset=_calendar_zone("london"))
    added = {(row["host"], int(row["_time"])): row["_span"]
             for row in result.records if row["_span"] != "7"}
    assert added == {("a", _at("london", 2025, 2, 15)): str(28 * 86400),
                     ("b", _at("london", 2025, 1)): str(31 * 86400)}


@pytest.mark.parametrize("times,span,options", [
    ([-1.7e308, 1.7e308], "1mon", {}),
    ([1767225600, 1e300], "70y", {}),
    ([1767225600], "1mon", {"range_end": 1e300}),
    ([1767225600], "1mon", {"range_start": -1e300}),
    ([1767225600, 1e15], "1mon", {}),
    ([1767225600, 10000000000], "1mon", {"max_buckets": 5}),
], ids=["both-ends", "far-row", "far-end", "far-start", "1e15", "lowered"])
def test_an_absurd_range_at_a_calendar_span_is_refused_at_once(times, span, options):
    started = time.process_time()
    text = _refusal(lambda: _calendar_fill(times, span, "utc", **options))
    assert time.process_time() - started < 2
    assert "span=%s would need more than" % span in text, text
    assert text.endswith(".") and "narrow the time range" in text.lower(), text
    assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)


def test_a_single_absurd_time_is_answered_not_crashed_on():
    for moment in (1e300, -1e300, 1.7e308, -1.7e308):
        assert _calendar_fill([moment], "1mon", "utc").filled_count == 0
        text = _refusal(lambda: _calendar_fill([moment], "1mon", "london"))
        assert "cannot place buckets" in text and _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, text


def test_the_bucket_limit_counts_calendar_buckets_exactly():
    want = _months("london", 2025, 1, 10)
    assert _times(_calendar_fill([want[0], want[9]], "1mon", max_buckets=10)) == want
    with pytest.raises(FillContinuousError, match="span=1mon would need more than 9 time"):
        _calendar_fill([want[0], want[9]], "1mon", max_buckets=9)
    with pytest.raises(FillContinuousError, match="more than 9 time buckets"):
        _calendar_fill([want[0]], "1mon", max_buckets=9, range_end=want[9] + 1)


def test_unbinned_rows_past_the_bucket_limit_say_to_bin_them():
    want = [_at("london", 2025, 1, day) for day in range(1, 7)]
    assert len(_times(_calendar_fill(want, "1mon", max_buckets=6))) == 6
    text = _refusal(lambda: _calendar_fill(want, "1mon", max_buckets=5))
    assert text == (
        "fillcontinuous span=1mon: the rows have more different times than the limit of 5 "
        "time buckets, so they are not binned by 1mon. Run bin _time span=1mon before stats.")


def test_more_unbinned_rows_than_the_largest_limit_are_refused_quickly():
    started = time.process_time()
    many = [1767225600 + second for second in range(DEFAULT_MAX_BUCKETS + 1)]
    text = _refusal(lambda: _calendar_fill(many, "70y", "utc"))
    assert time.process_time() - started < 10
    assert text.endswith("bin _time span=70y before stats.") and \
        _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, text


def test_the_row_limit_names_the_calendar_span_and_not_a_number():
    want = _months("london", 2025, 1, 4)
    text = _refusal(lambda: _calendar_fill(
        [want[0], want[3]], "1mon", hosts=["a", "b"], max_rows=7))
    assert "4 bucket(s) across 2 series would produce 8 rows" in text, text


@pytest.mark.parametrize("zone", ["kolkata", "sao_paulo"])
def test_a_zone_that_stopped_changing_is_read_for_a_calendar_span_only(zone):
    moment = 1767225600                      # January 2026
    want = {"kolkata": 19800, "sao_paulo": -10800}[zone]
    assert _calendar_zone(zone)(moment) == want
    assert _calendar_zone(zone)(4102444800) == want      # the offset holds
    # Day and week spans keep the answer they had.
    plain = parse_splunk_tz(_captured_tz(zone))
    assert plain is None or plain(moment) is None


def test_reading_for_a_calendar_span_still_gives_no_answer_past_a_zone_that_changes():
    london = _calendar_zone("london")
    assert london(4102444800) is None and london(-1e12) is None
    assert london(float("nan")) is None


def test_a_constant_offset_that_disagrees_with_the_types_is_not_read():
    good = "### SERIALIZED TIMEZONE FORMAT 1.0;C3600;Y3600 NW 42 53 54;Y0 NW 47 4D 54;@100 1;@200 0;$"
    assert parse_splunk_tz(good, calendar=True)(1e9) == 3600
    assert parse_splunk_tz(good) is None
    assert parse_splunk_tz(good.replace("C3600", "C0"), calendar=True) is None
    assert parse_splunk_tz(good.replace("@200 0;", "@200 0;F;"), calendar=True) is None


def test_the_first_day_of_a_month_agrees_with_datetime():
    from datetime import date
    epoch = date(1970, 1, 1)
    for year in itertools.chain(range(1, 12), range(1580, 2420), range(9990, 10000)):
        for month in range(1, 13):
            index = year * 12 + month - 1
            day = (date(year, month, 1) - epoch).days
            assert _first_day_of_month(index) == day, (year, month)
            assert _month_of_day(day) == index and _month_of_day(day + 27) == index
            assert _month_of_day(day - 1) == index - 1


# The warning's own names for rows as far apart as months, quarters and years.
_CALENDAR_ADVICE = re.compile(
    r"For (monthly|quarterly|yearly) rows give span=(\w+), else run "
    r"bin _time span=(\w+) before stats\.\Z")


@pytest.mark.parametrize("step,month,width,kind,calendar", [
    (1, 1, "31d", "monthly", "1mon"),
    (3, 1, "92d", "quarterly", "1q"),
    (3, 2, "92d", "quarterly", "1q"),
    (3, 3, "92d", "quarterly", "1q"),
    (12, 1, "365d", "yearly", "1y"),
    (12, 4, "365d", "yearly", "12mon"),
], ids=["monthly", "quarterly", "quarterly-from-february", "quarterly-from-march",
        "yearly", "yearly-from-april"])
def test_calendar_rows_with_no_span_are_told_the_calendar_span_that_fills_them(
        step, month, width, kind, calendar):
    want = _months("utc", 2022, month, {1: 9, 3: 9, 12: 6}[step], step=step)
    rows = [{"_time": str(moment), "host": "a"} for moment in want]
    result = fill(rows, ["host"], utc_offset=_calendar_zone("utc"))
    text = off_grid_message(result.off_grid_pair, result.off_grid_count, result.span, True)
    assert result.off_grid_count and "span=%s (inferred) apart" % width in text, text
    said = _CALENDAR_ADVICE.search(text)
    assert said and said.groups() == (kind, calendar, width), text
    # The span the warning names, taken from the warning: it fills every gap
    # and no real row is off it.
    filled = _calendar_fill([want[0], want[-1]], said.group(2), "utc")
    assert _times(filled) == want and filled.off_grid_count == 0


# 28.5 and 30 days and an hour are within a month's lengths but not whole days.
def _general_warning(seconds, note):
    """The whole off-grid warning as it read before calendar spans were named."""
    written = span_text(seconds)
    return ("fillcontinuous: real rows at _time 1767225600 and 1767231000 are not a whole "
            "number of span=%s%s apart (1 such gap), so filled rows miss them. Run bin _time "
            "span=%s before stats, or match the span to the bin." % (written, note, written))


@pytest.mark.parametrize("days", [27, 28.5, 30 + 1.0 / 24, 31 + 1.0 / 24, 32, 61,
                                  88, 93, 364, 367])
def test_an_inferred_span_of_any_other_length_keeps_the_general_advice(days):
    text = off_grid_message((1767225600, 1767231000), 1, days * 86400.0, True)
    assert text == _general_warning(days * 86400.0, " (inferred)")


@pytest.mark.parametrize("days", [27, 28, 30, 31, 32, 88, 90, 92, 93, 364, 365, 366, 367])
def test_a_typed_span_as_long_as_a_month_or_a_year_keeps_the_general_advice(days):
    text = off_grid_message((1767225600, 1767231000), 1, days * 86400.0, False)
    assert text == _general_warning(days * 86400.0, "")


@pytest.mark.parametrize("days,kind,calendar", [
    (28, "monthly", "1mon"), (29, "monthly", "1mon"), (30, "monthly", "1mon"),
    (31, "monthly", "1mon"), (89, "quarterly", "1q"), (90, "quarterly", "1q"),
    (91, "quarterly", "1q"), (92, "quarterly", "1q"), (365, "yearly", "1y"),
    (366, "yearly", "1y"),
])
def test_an_inferred_span_as_long_as_a_calendar_one_names_it_before_the_bin_advice(
        days, kind, calendar):
    # 1767225600 is 1 January 2026.
    text = off_grid_message((1767225600, 1767231000), 1, days * 86400.0, True)
    written = "%dw" % (days // 7) if days % 7 == 0 else "%dd" % days
    assert text.endswith(
        "apart (1 such gap), so filled rows miss them. For %s rows give span=%s, else "
        "run bin _time span=%s before stats." % (kind, calendar, written)), text


@pytest.mark.parametrize("day,month,calendar", [
    # Local midnight on the 1st at the two ends of the world's offsets, and in
    # UTC: day 20454 is 1 January 2026, 20788 is 1 December, 20485 is 1 February.
    (20454, "January", "1y"), (20788, "December", "12mon"), (20485, "February", "12mon"),
])
@pytest.mark.parametrize("hours", [14, 0, -12])
def test_yearly_rows_are_told_1y_only_when_they_begin_in_january(day, month, calendar, hours):
    first = day * 86400 - hours * 3600
    text = off_grid_message((first, first + 3600), 1, 365 * 86400.0, True)
    said = _CALENDAR_ADVICE.search(text)
    assert said and said.group(2) == calendar, (month, text)


@pytest.mark.parametrize("option,bound", [("range_start", float("-inf")),
                                          ("range_end", float("inf"))])
def test_the_calendar_grid_refuses_a_range_that_is_not_finite_on_its_own(option, bound):
    with pytest.raises(FillContinuousError, match="%s=" % option.split("_")[1]):
        build_calendar_grid([1767225600], parse_span("1mon"),
                            utc_offset=_calendar_zone("utc"), **{option: bound})


@pytest.mark.parametrize("days", [28, 29, 30, 31, 89, 90, 91, 92, 365, 366])
def test_the_advice_for_a_month_long_span_survives_the_cut_of_hostile_times(days):
    for pair in ((1e300, 2e300), (-1e300, 1e300), (-1.7e308, 1.7e308),
                 (1767225600.123456, 1767231000.654321), (-1e15 - 0.5, 5e-324)):
        for count in (1, 10 ** 12):
            text = off_grid_message(pair, count, days * 86400.0, True)
            # splunkd counts bytes.
            assert len(text.encode("utf-8")) < 256, (len(text), text)
            said = _CALENDAR_ADVICE.search(text)
            assert said, text
            assert "(inferred) apart" in text, text
    assert "..." in off_grid_message((1e300, 2e300), 10 ** 12, days * 86400.0, True)


def test_the_calendar_grid_on_its_own_takes_no_times_and_no_limit():
    span = parse_span("1mon")
    assert build_calendar_grid([], span) == ([], {}, [])
    grid, _, _ = build_calendar_grid(
        [1767225600, 1772323200], span, max_buckets=None, utc_offset=_calendar_zone("utc"))
    assert grid == [1767225600, 1769904000, 1772323200]


def test_an_absurd_start_is_the_bucket_limit_in_a_zone_whose_data_ends():
    # Measured before any lookup: London has no offset for -1e300, and the
    # range, not the zone's data, is what is wrong with it.
    text = _refusal(lambda: _calendar_fill([1767225600], "1mon", range_start=-1e300))
    assert "would need more than 100000 time buckets from start=-1e300" in text, text


@pytest.mark.parametrize("span", [0, -3600])
def test_fill_refuses_a_span_of_zero_or_less(span):
    text = _refusal(fill, [{"_time": "0", "host": "a"}], ["host"], span)
    assert text == "Span must be greater than zero."


# ---------------------------------------------------------------------------
# A day typed in hours is bin's fixed grid, not local days (#454)
# ---------------------------------------------------------------------------
# On the dev Splunk bin and timechart put 24h, 48h, 1440m, 86400s, 86400 and 168h
# on whole multiples of the span from the epoch in every zone, and 1d and 1w on
# local midnights.

_CLOCK_SPANS = [("24h", 86400), ("48h", 172800), ("1440m", 86400), ("86400s", 86400),
                ("86400", 86400), ("168h", 604800)]
# 15 February to 15 April and 1 October to 30 November 2026: each holds that
# season's change in London and in New York.
_SPRING = (1771113600, 1776211200)
_AUTUMN = (1790812800, 1795996800)


def _multiples(span, window):
    first, last = window
    return [i * span for i in range(first // span, last // span + 1)]


@pytest.mark.parametrize("zone", ["london", "new_york"])
@pytest.mark.parametrize("window", [_SPRING, _AUTUMN], ids=["spring", "autumn"])
@pytest.mark.parametrize("option", ["end", "start"])
@pytest.mark.parametrize("typed,seconds", _CLOCK_SPANS)
def test_buckets_added_past_a_clock_change_are_on_bins_fixed_grid(
        typed, seconds, option, window, zone):
    """The rows are all on one side of the change, so they cannot show the grid."""
    offset = parse_splunk_tz(_captured_tz(zone))
    expected = _multiples(seconds, window)
    if option == "end":
        times, bounds = expected[:2], {"range_end": expected[-1] + 3600}
    else:
        times, bounds = expected[-2:], {"range_start": expected[0] + 3600}
    grid = build_grid(times, parse_span(typed), utc_offset=offset, **bounds)
    assert grid == expected


@pytest.mark.parametrize("zone", ["london", "new_york"])
def test_one_gap_over_both_clock_changes_is_filled_on_bins_fixed_grid(zone):
    """28 February and 10 November: the local gap is whole days too."""
    times = [1772236800, 1794268800]
    grid = build_grid(times, parse_span("24h"),
                      utc_offset=parse_splunk_tz(_captured_tz(zone)))
    assert grid == list(range(times[0], times[1] + 1, 86400))


@pytest.mark.parametrize("zone", ["london", "new_york"])
def test_a_left_out_span_fills_a_gap_over_both_changes_in_local_days(zone):
    """The documented limit: 24h rows on 27 and 28 February and 10 November."""
    offset = parse_splunk_tz(_captured_tz(zone))
    times = [1772150400, 1772236800, 1794268800]
    records = [{"_time": str(moment), "host": "a"} for moment in times]
    result = fill(records, ["host"], utc_offset=offset)
    filled = [float(record["_time"]) for record in result.records]
    assert result.span == 86400
    assert {(moment + offset(moment)) % 86400 for moment in filled} == {
        (times[0] + offset(times[0])) % 86400}
    assert {moment % 86400 for moment in filled} == {0, 82800}


# 1 November 2026 00:00 UTC, which in London is also its local midnight.
_LONDON_WINTER_ROW = 1793491200


def test_where_both_grids_coincide_the_typed_unit_decides():
    offset = parse_splunk_tz(_captured_tz("london"))
    start = 1792700000          # 22 October, in summer time
    fixed = list(range(start - start % 86400, _LONDON_WINTER_ROW + 1, 86400))
    hours = build_grid([_LONDON_WINTER_ROW], parse_span("24h"), range_start=start,
                       utc_offset=offset)
    assert hours == fixed
    days = build_grid([_LONDON_WINTER_ROW], parse_span("1d"), range_start=start,
                      utc_offset=offset)
    assert days == [1792623600, 1792710000, 1792796400, 1792882800] + fixed[4:]
    # A plain number, the inferred span, names no unit and keeps local days.
    assert build_grid([_LONDON_WINTER_ROW], 86400.0, range_start=start,
                      utc_offset=offset) == days


@pytest.mark.parametrize("zone,midnights", [
    # 28 and 29 October, then 30 and 31 March for London; New York likewise.
    ("new_york", [1793160000, 1793246400]),
    ("london", [1774825200, 1774911600]),
])
def test_rows_binned_at_1d_and_filled_with_24h_keep_local_midnight(zone, midnights):
    """Guard: outside UTC their midnights are off the fixed grid, which shows it."""
    offset = parse_splunk_tz(_captured_tz(zone))
    bounds = {"range_start": midnights[0] - 20 * 86400,
              "range_end": midnights[-1] + 20 * 86400, "utc_offset": offset}
    days = build_grid(midnights, parse_span("1d"), **bounds)
    assert build_grid(midnights, parse_span("24h"), **bounds) == days
    assert {(moment + offset(moment)) % 86400 for moment in days} == {0}


def test_one_row_off_the_fixed_grid_keeps_local_days():
    """Guard: 1d rows of a London winter are on the grid, a summer one is not."""
    offset = parse_splunk_tz(_captured_tz("london"))
    times = [1792796400, _LONDON_WINTER_ROW]       # 24 October and 1 November
    bounds = {"range_end": times[-1] + 3 * 86400, "utc_offset": offset}
    assert build_grid(times, parse_span("24h"), **bounds) == build_grid(
        times, parse_span("1d"), **bounds)


@pytest.mark.parametrize("typed", ["24h", "48h", "168h"])
def test_a_clock_span_without_a_zone_is_the_fixed_grid_as_before(typed):
    seconds = parse_span(typed)
    expected = _multiples(int(seconds), _AUTUMN)
    assert build_grid(expected[:2], seconds, range_end=expected[-1] + 1) == expected


def test_clock_span_rows_on_both_sides_of_a_change_are_on_the_grid():
    offset = parse_splunk_tz(_captured_tz("new_york"))
    times = _multiples(86400, _AUTUMN)[::7]
    assert off_grid_gaps(times, parse_span("24h"), offset) == (0, None)


@pytest.mark.parametrize("typed", ["24h", "1440m", "86400s", "86400", "168h", "1h", "90s",
                                   "250ms", "100us", "36h"])
def test_a_span_typed_in_hours_or_less_says_so(typed):
    from fillcontinuous_core import ClockSpan
    assert isinstance(parse_span(typed), ClockSpan)


@pytest.mark.parametrize("typed", ["1d", "2days", "1w", "2weeks", "1mon", "1q", "1y"])
def test_a_span_typed_in_days_or_longer_units_is_not_a_clock_span(typed):
    from fillcontinuous_core import ClockSpan
    assert not isinstance(parse_span(typed), ClockSpan)


@pytest.mark.parametrize("typed,said", [
    ("24h", "24h"), ("1440m", "24h"), ("86400", "24h"), ("48h", "48h"), ("168h", "168h"),
    ("36h", "36h"), ("90m", "90m"), ("1d", "1d"), ("7d", "1w"), ("2w", "2w"),
])
def test_span_text_keeps_a_day_typed_in_hours_in_hours(typed, said):
    span = parse_span(typed)
    assert span_text(span) == said
    again = parse_span(span_text(span))
    assert (again, type(again)) == (span, type(span))


@pytest.mark.parametrize("typed,said,other", [("24h", "24h", "1d"), ("1d", "1d", "24h")])
def test_the_off_grid_warning_names_the_bin_that_was_typed(typed, said, other):
    result = fill([{"_time": str(T), "host": "a"} for T in (1793232000, 1793361600)],
                  ["host"], span=parse_span(typed))
    message = off_grid_message(result.off_grid_pair, result.off_grid_count,
                               result.span, False)
    assert "of span=%s apart" % said in message
    assert message.endswith("Run bin _time span=%s before stats, or match the span to the bin."
                            % said)
    assert "span=%s" % other not in message


def test_the_warning_for_a_huge_clock_span_stays_under_the_cut():
    span = parse_span("9" * 300 + "h")
    message = off_grid_message((-1.7e308, 1.7e308), 10 ** 9, span, False)
    assert len(message.encode("utf-8")) < 256, message
    assert message.endswith("or match the span to the bin."), message


def test_a_1w_span_still_follows_local_weeks_where_168h_is_fixed():
    """1 January 2026, a Thursday midnight in London too, is on both grids."""
    offset = parse_splunk_tz(_captured_tz("london"))
    row, week = 1767225600, 7 * 86400
    bounds = {"range_end": row + 20 * week, "utc_offset": offset}
    local = build_grid([row], parse_span("1w"), **bounds)
    assert {(moment + offset(moment)) % 86400 for moment in local} == {0}
    assert local[-1] % week != 0          # the clocks went forward on the way
    fixed = build_grid([row], parse_span("168h"), **bounds)
    assert fixed == [row + i * week for i in range(20)]


# ---------------------------------------------------------------------------
# Rows added between events leave Splunk's own event fields empty (#459)
# ---------------------------------------------------------------------------
# Typed out here, not imported: this is what holds the code to the decided list.
_SPLUNKS_OWN = (
    "host", "index", "source", "sourcetype", "splunk_server", "splunk_server_group",
    "linecount", "punct", "eventtype", "tag", "tag::eventtype", "timestartpos",
    "timeendpos", "date_hour", "date_mday", "date_minute", "date_month",
    "date_second", "date_wday", "date_year", "date_zone",
)


def _event(moment, **fields):
    return dict({"_time": str(moment), "app": "a", "_raw": "line"}, **fields)


def _added_rows(records, group=("app",), **options):
    result = fill(records, list(group), span=HOUR, marker_field="added", **options)
    return [row for row in result.records if row.get("added") == "1"]


@pytest.mark.parametrize("name", _SPLUNKS_OWN)
def test_a_row_added_between_events_has_no_value_in_splunks_own_field(name):
    rows = _added_rows([_event(0, **{name: "x"}), _event(7200, **{name: "y"})])
    assert [row.get(name) for row in rows] == [None]


@pytest.mark.parametrize("mark", [
    "_raw", "_cd", "_indextime", "_bkt", "_serial", "_si", "_sourcetype"])
def test_any_one_hidden_field_shows_the_rows_are_events(mark):
    records = [{"_time": str(moment), "app": "a", "source": "s", mark: "1"}
               for moment in (0, 7200)]
    assert [row.get("source") for row in _added_rows(records)] == [None]


@pytest.mark.parametrize("fillvalue,said", [("none", "none"), ("", None), (None, "0")])
def test_no_fillvalue_brings_splunks_fields_back(fillvalue, said):
    rows = _added_rows([_event(0, source="s", bytes="1"), _event(7200, source="s", bytes="2")],
                       fillvalue=fillvalue)
    assert [(row.get("source"), row["bytes"]) for row in rows] == [(None, said)]


def test_a_grouped_event_field_carries_its_series_value():
    records = [_event(0, source="s1", index="main"), _event(7200, source="s1", index="main"),
               _event(0, source="s2", index="main")]
    rows = _added_rows(records, group=("source",))
    assert sorted(row["source"] for row in rows) == ["s1", "s2", "s2"]
    assert [row.get("index") for row in rows] == [None, None, None]


@pytest.mark.parametrize("event_at", [0, 2], ids=["first", "last"])
def test_one_event_among_results_leaves_the_fields_empty_on_every_added_row(event_at):
    records = [{"_time": str(moment), "app": "a", "source": "s", "count": "1"}
               for moment in (0, 7200, 14400)]
    records[event_at]["_raw"] = "line"
    rows = _added_rows(records)
    assert [(row.get("source"), row["count"]) for row in rows] == [(None, "0")] * 2


def test_an_event_that_is_passed_through_does_not_make_results_events():
    """It has no numeric _time, so nothing is filled beside it."""
    records = [{"_time": "0", "app": "a", "source": "s"},
               {"_time": "7200", "app": "a", "source": "s"},
               {"app": "a", "source": "s", "_raw": "line"}]
    assert [row["source"] for row in _added_rows(records)] == ["0"]


@pytest.mark.parametrize("extra", [{}, {"_raw": None, "_cd": None}],
                         ids=["no hidden field", "a column with no value"])
def test_results_keep_the_fill_value_in_a_field_named_as_splunks_own(extra):
    """After stats a column named source is a number. One chunk's rows share
    their columns, so such a row can have a _raw key with nothing in it."""
    records = [dict({"_time": str(moment), "app": "a", "source": "3"}, **extra)
               for moment in (0, 7200)]
    assert [row["source"] for row in _added_rows(records)] == ["0"]


@pytest.mark.parametrize("name", [
    "bytes", "status", "date_of_birth", "Source", "tags", "source_type"])
def test_a_field_of_the_events_own_keeps_the_fill_value(name):
    rows = _added_rows([_event(0, **{name: "1"}), _event(7200, **{name: "2"})])
    assert [row[name] for row in rows] == ["0"]


def test_real_events_come_back_unchanged():
    records = [_event(0, source="s", index="main", _cd="1:2"),
               _event(7200, source="t", index="main", _cd="1:3")]
    given = [dict(record) for record in records]
    result = fill(records, ["app"], span=HOUR)
    assert [result.records[0], result.records[2]] == given
    assert records == given


def test_a_misspelt_group_by_field_over_events_is_still_offered_splunks_field():
    with pytest.raises(FillContinuousError) as refused:
        fill([_event(0, source="s")], ["sourc"], span=HOUR)
    assert "sourc (did you mean source?)" in str(refused.value)


@pytest.mark.parametrize("sid,real_time", [
    ("rt_1798683454.18", True),
    ("rt_scheduler__admin__a", True),
    ("rt_md_1798683454.2", True),
    ("rt_", True),
    ("1798683454.19", False),
    ("scheduler__admin__rt_1", False),
    ("subsearch_rt_1798683454.2", False),
    ("RT_1.2", False),
    ("rt", False),
    (" rt_1", False),
    ("", False),
    (None, False),
    (0, False),
    (b"rt_1", False),
    (["rt_1"], False),
    ("rt_\ud800", True),
    ("x" * 100000, False),
])
def test_a_real_time_search_is_told_by_the_start_of_its_id(sid, real_time):
    from fillcontinuous_core import is_realtime_sid

    assert is_realtime_sid(sid) is real_time


def test_the_real_time_notes_say_which_end_fell_back_and_why():
    from fillcontinuous_core import realtime_note

    start, end = realtime_note("start"), realtime_note("end")
    assert start == ("fillcontinuous start=earliest: a real-time search gives the command no "
                     "earliest time, so filling starts at the first bucket with data.")
    assert end == ("fillcontinuous end=latest: a real-time search gives the command no "
                   "latest time, so filling ends at the last bucket with data.")
    assert max(len(start.encode("utf-8")), len(end.encode("utf-8"))) < 256


@pytest.mark.parametrize("record", [
    {}, {"_time": None}, {"_time": ""}, {"_time": "  "}, {"_time": []},
    {"_time": ["0", "7200"]}, {"_time": ("0", "7200")},
])
@pytest.mark.parametrize("good", [0, 1])
def test_a_row_without_one_time_value_is_counted_as_undated(record, good):
    rows = [{"_time": "0", "host": "A"}] * good + [dict(record, host="B")]

    result = fill(rows, ["host"], span=100)

    assert (result.skipped_count, result.undated_count) == (1, 1)


@pytest.mark.parametrize("value", [
    "x", "2026-01-01 00:00", "inf", "-inf", "nan", "1e400", float("inf"), True,
])
@pytest.mark.parametrize("good", [0, 1])
def test_a_row_whose_time_is_not_a_finite_number_is_not_undated(value, good):
    rows = [{"_time": "0", "host": "A"}] * good + [{"_time": value, "host": "B"}]

    result = fill(rows, ["host"], span=100)

    assert (result.skipped_count, result.undated_count) == (1, 0)


def test_undated_rows_are_counted_apart_from_the_rows_with_text():
    rows = [{"host": "A"}, {"_time": "", "host": "A"}, {"_time": "noon", "host": "A"}]

    result = fill(rows, ["host"], span=100)

    assert (result.skipped_count, result.undated_count) == (3, 2)


@pytest.mark.parametrize("skipped", [1, 10 ** 9])
@pytest.mark.parametrize("undated_of", [lambda n: 0, lambda n: n // 2, lambda n: n])
@pytest.mark.parametrize("nothing_filled", [False, True])
def test_every_warning_for_rows_without_a_time_is_shown_whole(skipped, undated_of, nothing_filled):
    """splunkd cuts a message at 255 bytes, and the advice is at the end."""
    undated = undated_of(skipped)

    text = no_time_message(skipped, undated, nothing_filled)

    assert len(text.encode("utf-8")) < 256, len(text)
    assert text.startswith("fillcontinuous ")
    assert "%d row(s) with no numeric _time" % skipped in text
    assert ("added no rows" in text) is nothing_filled
    assert text.endswith(
        "with strptime first." if not undated else
        "or use strptime on text." if undated < skipped else
        "and check any strptime format.")
    # The old advice, which the person has usually followed already.
    assert not re.search(r"\brun (bin|stats)\b|\bbin\b", text)
    assert ("without one value" in text) is (0 < undated < skipped)


# ---------------------------------------------------------------------------
# An added row writes _time as the real rows do (item 512)
# ---------------------------------------------------------------------------

# Splunk groups by the text of _time: .25 beside .250 is two groups for one time.
NEW_YEAR = 1767225600


def _bin_text(microseconds, decimals):
    """_time as bin writes it: a fixed number of decimals, whole seconds included."""
    sign = "-" if microseconds < 0 else ""
    whole, fraction = divmod(abs(microseconds), 1000000)
    return sign + str(whole) + ("." + ("%06d" % fraction)[:decimals] if decimals else "")


def _texts(result):
    return [r["_time"] for r in result.records]


@pytest.mark.parametrize("span,step,decimals", [
    ("250ms", 250000, 3), ("100ms", 100000, 3), ("1ds", 100000, 1),
    ("25cs", 250000, 2), ("100us", 100, 6), ("1s", 1000000, 3), ("1s", 1000000, 0),
])
@pytest.mark.parametrize("second", [NEW_YEAR, 0, -NEW_YEAR])
def test_added_rows_write_time_as_bin_does(span, step, decimals, second):
    """Buckets between the rows and from start= and end=, a whole second among them."""
    written = [_bin_text(second * 1000000 + k * step, decimals) for k in range(-5, 6)]
    rows = [{"_time": written[k], "host": "a", "count": "1"} for k in (3, 7)]

    result = fill(rows, ["host"], span=parse_span(span),
                  range_start=float(written[0]),
                  range_end=float(_bin_text(second * 1000000 + 6 * step, decimals)))

    assert _texts(result) == written


def test_two_series_group_by_the_text_of_time_into_one_group_per_bucket():
    rows = [{"_time": t, "host": h, "count": "1"} for t, h in [
        ("1767225600.000", "a"), ("1767225600.250", "b"),
        ("1767225600.750", "a"), ("1767225601.250", "b")]]

    result = fill(rows, ["host"], span=parse_span("250ms"))

    hosts = collections.defaultdict(list)
    for record in result.records:
        hosts[record["_time"]].append(record["host"])
    assert dict(hosts) == {
        "1767225600.%s" % part: ["a", "b"] for part in ("000", "250", "500", "750")
    } | {"1767225601.000": ["a", "b"], "1767225601.250": ["a", "b"]}


def test_an_added_row_copies_the_first_spelling_in_its_bucket():
    """Two searches appended. Real rows are never rewritten, and the counts differ,
    so a bucket with no real row takes no trailing zeros."""
    rows = [{"_time": "0.250", "host": "a"}, {"_time": "0.25", "host": "b"},
            {"_time": "0.750", "host": "c"}]

    result = fill(rows, ["host"], span=0.25)

    assert [(r["_time"], r["host"]) for r in result.records] == [
        ("0.250", "a"), ("0.25", "b"), ("0.250", "c"),
        ("0.5", "a"), ("0.5", "b"), ("0.5", "c"),
        ("0.750", "a"), ("0.750", "b"), ("0.750", "c"),
    ]


def test_rows_with_different_decimals_leave_empty_buckets_without_trailing_zeros():
    rows = [{"_time": "3600.5"}, {"_time": "3603"}]

    result = fill(rows, [], span=1, range_start=3599.5)

    assert _texts(result) == ["3599.5", "3600.5", "3601.5", "3602.5", "3603"]


def test_rows_with_different_decimals_still_give_their_own_text():
    """A spelling that says nothing about decimals is copied like any other."""
    rows = [{"_time": "1.7672256e9", "host": "a"}, {"_time": "1767225602.00", "host": "b"}]

    result = fill(rows, ["host"], span=1)

    assert _texts(result) == [
        "1.7672256e9", "1.7672256e9", "1767225601.00", "1767225601.00",
        "1767225602.00", "1767225602.00",
    ]


def test_ten_microsecond_rows_are_never_written_with_an_exponent():
    rows = [{"_time": "0.000000"}, {"_time": "0.000030"}]

    result = fill(rows, [], span=parse_span("10us"))

    assert _texts(result) == ["0.000000", "0.000010", "0.000020", "0.000030"]


def test_microsecond_rows_with_no_shared_decimals_are_never_written_with_an_exponent():
    rows = [{"_time": "0"}, {"_time": "0.00003"}]

    result = fill(rows, [], span=parse_span("10us"))

    assert _texts(result) == ["0", "0.00001", "0.00002", "0.00003"]


def test_a_float_step_just_short_of_a_whole_second_is_written_as_that_second():
    rows = [{"_time": "1767225600.700"}, {"_time": "1767225601.300"}]

    result = fill(rows, [], span=0.1)

    assert _texts(result) == [
        "1767225600.%d00" % tenth for tenth in (7, 8, 9)
    ] + ["1767225601.%d00" % tenth for tenth in (0, 1, 2, 3)]


def test_a_float_step_just_short_of_a_whole_second_gets_no_trailing_zero():
    """0.3 + 9 * 0.3 is 2.9999999999999996. The counts differ, so it is 3, not 3.0."""
    result = fill([{"_time": "0.3"}, {"_time": "3.90"}], [], span=0.3)

    assert _texts(result)[9:11] == ["3", "3.3"]


def test_a_time_far_from_today_is_written_without_the_floats_noise():
    """Six forced decimals would give 10000000000.200001 and .799999."""
    rows = [{"_time": "10000000000.0"}, {"_time": "10000000001.0"}]

    result = fill(rows, [], span=0.2)

    assert _texts(result)[1:-1] == ["10000000000.%d" % tenth for tenth in (2, 4, 6, 8)]


def test_a_very_long_run_of_decimals_is_not_copied_into_empty_buckets():
    zeros = "." + "0" * 100000
    rows = [{"_time": "1767225600" + zeros}, {"_time": "1767225602" + zeros}]

    result = fill(rows, [], span=1)

    assert _texts(result)[1] == "1767225601.000000"


def test_rows_at_whole_seconds_keep_every_digit_of_a_finer_bucket():
    result = fill([{"_time": "0"}, {"_time": "1"}], [], span=0.25)

    assert _texts(result) == ["0", "0.25", "0.5", "0.75", "1"]


def test_a_time_given_as_a_number_is_not_copied_to_an_added_row():
    rows = [{"_time": 0.25, "host": "a"}, {"_time": "0.250", "host": "b"},
            {"_time": 0.75, "host": "c"}]

    result = fill(rows, ["host"], span=0.25)

    assert _texts(result) == [
        0.25, "0.250", "0.250", "0.500", "0.500", "0.500", "0.750", "0.750", 0.75,
    ]


def test_real_rows_leave_with_the_time_text_they_came_with():
    """Held against the texts, not the input rows: fill hands back the same objects,
    so a row rewritten in place would equal itself."""
    written = [" 3600.250 ", "3601", "3601.50000000"]
    rows = [{"_time": t, "host": "a", "count": "1"} for t in written]

    result = fill(rows, ["host"], span=0.25)

    assert [r["_time"] for r in result.records if r["count"] == "1"] == written


# ---------------------------------------------------------------------------
# A span with a snap: 1w@w1 (#524)
# ---------------------------------------------------------------------------
# What bin takes after the @ was read from the dev Splunk: a week snaps to a
# weekday (w0 to w7, w and week), and it silently ignores any other text there,
# which gives weeks that begin on another day. The sets are written out here, not
# read from the command, so a snap it lost would be noticed.
_WEEKDAY_SNAP_WORDS = ["w", "week", "w0", "w1", "w2", "w3", "w4", "w5", "w6", "w7"]
_SNAP_ENDING = "give the span without the @ part."
_WEEK_SNAPS_SAID = "w or a day from w0 (Sunday) to w6 (Saturday)"


@pytest.mark.parametrize("snap", _WEEKDAY_SNAP_WORDS)
def test_a_week_takes_every_weekday_snap_bin_uses(snap):
    span = parse_span("1w@" + snap)
    assert span == 604800.0 and not isinstance(span, ClockSpan)
    # The off-grid warning writes the span back, and without the weekday its
    # bin advice would move the weeks to another day.
    assert span_text(span) == "1w@" + snap


@pytest.mark.parametrize("typed,width", [
    ("w@w1", "1w"), ("2w@w1", "2w"), ("1week@w1", "1w"), ("1W@w1", "1w"),
    ("1w @w1", "1w"), (" 1w@w1 ", "1w"), ("14d@w1", "14d"), ("2d@w2", "2d"),
    ("1d@w", "1d"),
])
def test_a_weekday_snap_is_taken_in_every_spelling_of_the_width(typed, width):
    assert parse_span(typed) == parse_span(width)
    assert span_text(parse_span(typed)).endswith("@" + typed.strip().split("@")[1])


@pytest.mark.parametrize("typed,plain", [
    ("1d@d", "1d"), ("12h@d", "12h"), ("24h@d", "24h"), ("1h@h", "1h"),
    ("30m@h", "30m"), ("1mon@mon", "1mon"), ("1q@q", "1q"), ("1y@y", "1y"),
    ("1d@day", "1d"), ("1mon@month", "1mon"), ("90@s", "90"), ("1h@w1", "1h"),
    ("500ms@s", "500ms"), ("1mon@w1", "1mon"), ("12mon@y", "12mon"),
    ("1d@years", "1d"), ("h@qtr", "1h"),
])
def test_a_snap_that_adds_nothing_gives_the_span_without_it(typed, plain):
    # The kind too: 24h@d stays a fixed length, as 24h is, and 12mon@y does not
    # become 1y.
    span, want = parse_span(typed), parse_span(plain)
    assert span == want and type(span) is type(want), (span, want)


@pytest.mark.parametrize("unit", _FIXED_SPELLINGS + [
    unit for units in _UNIT_SPELLINGS.values() for unit in units])
def test_a_span_not_in_weeks_takes_any_unit_of_a_second_or_more_as_its_snap(unit):
    if unit in ("us", "ms", "cs", "ds"):
        text = _refusal(parse_span, "1d@" + unit)
        assert text.startswith("Could not read span") and text.endswith(_SNAP_ENDING), text
    else:
        assert parse_span("12h@" + unit) == 43200.0


@pytest.mark.parametrize("snap", [
    "w1+6h", "foo", "w8", "w9", "", "W1", "week1", "weeks", "w01", "mon", "d",
    " w1", "w1-1d", "w1@w1", "+6h",
])
def test_a_week_refuses_a_snap_bin_would_ignore(snap):
    for typed in ("1w@" + snap, "2w@" + snap, "w@" + snap):
        # A trailing space is stripped before the @ is looked at.
        text = _refusal(parse_span, typed)
        assert text.startswith("Could not read span '%s'." % typed.strip()), text
        assert _WEEK_SNAPS_SAID in text and text.endswith(_SNAP_ENDING), text
        assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)


@pytest.mark.parametrize("typed", [
    "1d@d+6h", "1d@foo", "1d@", "1mon@w8", "1h@h+5m", "24h@D", "1y@", "1d@ d",
    "1d@d@d",
])
def test_any_other_span_refuses_a_snap_that_is_no_unit(typed):
    text = _refusal(parse_span, typed)
    assert text.startswith("Could not read span '%s'." % typed), text
    assert "it takes one unit, such as d, w1 or mon" in text, text
    assert text.endswith(_SNAP_ENDING), text
    assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)


@pytest.mark.parametrize("typed,said", [
    ("@w1", "Use a number followed by a unit"),
    ("@", "Use a number followed by a unit"),
    ("1.2.3h@d", "Use a number followed by a unit"),
    ("1x@w1", "Unknown span unit 'x'"),
    ("1ns@d", "Unknown span unit 'ns'"),
    ("5mon@mon", "is not a calendar span Splunk's bin makes"),
    ("5mon@foo", "is not a calendar span Splunk's bin makes"),
    ("0d@d", "must be greater than zero"),
    ("9" * 400 + "w@w1", "is too large"),
])
def test_a_span_that_is_wrong_before_the_at_is_told_so_first(typed, said):
    text = _refusal(parse_span, typed)
    assert said in text, text
    assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)


@pytest.mark.parametrize("typed", [
    width + "@" + snap
    for width in ("1w", "1d", "1mon", "9" * 300 + "x", "1" * 300 + "mon")
    for snap in ("x" * 300, "\U0001d7d7" * 300, "a\nb{0}" * 100)
], ids=lambda typed: ascii(typed[:6] + typed.split("@")[1][:4]))
def test_every_snap_refusal_fits_what_splunkd_shows(typed):
    text = _refusal(parse_span, typed)
    assert "\n" not in text
    assert _bytes(text) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(text), text)
    if typed.startswith(("1w@", "1d@", "1mon@")):
        assert text.endswith(_SNAP_ENDING), text


@pytest.mark.parametrize("typed", [
    "1w@" + "w" * 10 ** 6, "1w" + " " * 10 ** 6 + "@w1!", "@" * 10 ** 6,
    "1w" + " " * 10 ** 6 + "!@w1",
], ids=["long-snap", "spaces-before-at", "only-ats", "spaces-then-bang"])
def test_parse_span_reads_a_long_span_with_a_snap_in_linear_time(typed):
    started = time.process_time()
    _refusal(parse_span, typed)
    assert time.process_time() - started < 2.0


@pytest.mark.parametrize("typed,plain", [
    ("1w@" + snap, "1w") for snap in _WEEKDAY_SNAP_WORDS] + [
    ("1d@d", "1d"), ("2d@w2", "2d"), ("12h@d", "12h"), ("24h@d", "24h"), ("1h@h", "1h"),
    ("30m@h", "30m"), ("1mon@mon", "1mon"), ("1q@q", "1q"), ("1y@y", "1y"),
])
def test_the_filled_rows_are_those_of_the_span_without_the_snap(typed, plain):
    span = parse_span(plain)
    width = span.months * 30 * 86400 if plain[-1] in "nqy" else span
    first = _at("london", 2026, 3, 30)
    rows = [{"_time": str(first), "host": "a"}]
    want, got = (fill([dict(row) for row in rows], ["host"], span=parse_span(text),
                      range_start=first - 3 * width, range_end=first + 3 * width,
                      utc_offset=_calendar_zone("london"))
                 for text in (plain, typed))
    assert got.records == want.records and len(got.records) > 3, got.records


def _london_rows(days):
    return [{"_time": str(_at("london", 2026, month, day)), "host": "a", "count": "1"}
            for month, day in days]


def test_weekly_rows_binned_on_mondays_are_filled_at_1w_w1_across_the_clock_change():
    rows = _london_rows([(3, 16), (3, 23), (4, 6)])
    result = fill(rows, ["host"], span=parse_span("1w@w1"),
                  utc_offset=parse_splunk_tz(_captured_tz("london")))
    assert _times(result) == [_at("london", 2026, month, day)
                              for month, day in ((3, 16), (3, 23), (3, 30), (4, 6))]
    assert (result.filled_count, result.off_grid_count) == (1, 0)


def test_one_monday_row_is_extended_on_mondays_by_start_and_end():
    rows = _london_rows([(3, 30)])
    result = fill(rows, ["host"], span=parse_span("1w@w1"),
                  range_start=_at("london", 2026, 3, 16),
                  range_end=_at("london", 2026, 4, 14),
                  utc_offset=parse_splunk_tz(_captured_tz("london")))
    assert _times(result) == [_at("london", 2026, month, day) for month, day in
                              ((3, 16), (3, 23), (3, 30), (4, 6), (4, 13))]


def test_the_rows_not_the_snap_decide_the_weekday():
    # Wednesdays, as bin span=1w could give them, filled at 1w@w1.
    rows = _london_rows([(3, 18), (4, 8)])
    offset = parse_splunk_tz(_captured_tz("london"))
    snapped = fill(rows, ["host"], span=parse_span("1w@w1"), utc_offset=offset)
    plain = fill(rows, ["host"], span=parse_span("1w"), utc_offset=offset)
    assert _times(snapped) == [_at("london", 2026, month, day)
                               for month, day in ((3, 18), (3, 25), (4, 1), (4, 8))]
    assert snapped.records == plain.records
    assert snapped.off_grid_count == 0


def test_the_off_grid_warning_keeps_the_weekday_in_its_bin_advice():
    pair = (1767225600, 1767312000)
    said = off_grid_message(pair, 1, parse_span("1w@w1"), False)
    assert "a whole number of span=1w@w1 apart" in said, said
    assert said.endswith(
        "Run bin _time span=1w@w1 before stats, or match the span to the bin."), said
    assert off_grid_message(pair, 1, parse_span("1w"), False).endswith(
        "Run bin _time span=1w before stats, or match the span to the bin.")


@pytest.mark.parametrize("typed,written", [
    ("2d@w2", "2d@w2"), ("14d@w1", "2w@w1"), ("7d@w", "1w@w"),
    # Not whole days: written in hours, where a weekday would mean nothing.
    ("2.5d@w7", "60h"), ("1.5w@w1", "252h"),
])
def test_a_snap_is_written_back_only_on_days_and_weeks(typed, written):
    assert span_text(parse_span(typed)) == written
    # What is written is a span the command takes, so it can be typed here too.
    assert parse_span(written) == parse_span(typed)


@pytest.mark.parametrize("typed", [
    "1w@mon", "h@foo", "w@d", "1us@d+6h", "0.000001s@", "1y@ d", "12mon@W1",
    "9" * 300 + "w@foo", "9" * 300 + "s@foo",
], ids=lambda typed: typed[-12:])
def test_leaving_the_at_part_out_gets_past_the_refusal(typed):
    assert _refusal(parse_span, typed).endswith(_SNAP_ENDING)
    parse_span(typed.split("@")[0])


@pytest.mark.parametrize("width", ["30s", "5m", "12h", "1d", "3d", "1mon", "2q", "5y"])
def test_the_snaps_the_refusal_names_are_taken(width):
    assert "such as d, w1 or mon" in _refusal(parse_span, width + "@foo")
    for snap in ("d", "w1", "mon"):
        assert parse_span("%s@%s" % (width, snap)) == parse_span(width)


@pytest.mark.parametrize("typed", [
    "9" * 300 + "w@week", "0." + "0" * 30 + "1d@w1", "1.00001w@week", "2.5d@w7",
])
def test_the_off_grid_warning_for_an_odd_span_with_a_snap_fits(typed):
    span = parse_span(typed)
    said = off_grid_message((-1.7e308, 1.7e308), 10 ** 12, span, False)
    assert _bytes(said) < _SPLUNKD_MESSAGE_LIMIT, (_bytes(said), said)
