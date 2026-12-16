"""Unit tests for the fillcontinuous gap-filling logic.

These exercise the pure core only, so they run without Splunk or splunklib.
"""

import pytest

from fillcontinuous_core import (
    DEFAULT_MAX_BUCKETS,
    FillContinuousError,
    build_grid,
    check_marker,
    check_range_bound,
    field_names,
    fill,
    infer_span,
    parse_span,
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


def test_parse_span_reads_bare_m_as_minutes_not_months():
    assert parse_span("1m") == 60.0


@pytest.mark.parametrize("text", ["1mon", "3month", "1q", "2quarters", "1y", "5years"])
def test_parse_span_rejects_calendar_units(text):
    with pytest.raises(FillContinuousError) as excinfo:
        parse_span(text)
    assert "calendar unit" in str(excinfo.value)


@pytest.mark.parametrize("text", ["", "abc", "1x", "h", "-5m", "1.2.3h"])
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
    assert build_grid([0], 100, range_end=300) == [0, 100, 200, 300]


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


def test_fill_refuses_to_guess_a_span_from_one_bucket():
    with pytest.raises(FillContinuousError) as excinfo:
        fill([_record(100, "A", "x", 1)], ["host"])
    assert "span" in str(excinfo.value)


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
    ]
    result = fill(records, ["host", "sourcetype"], span=100)

    gap = [r for r in result.records if r["_time"] == "200"][0]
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


def test_fill_extends_to_an_explicit_range():
    records = [_record(200, "A", "x", 1)]
    result = fill(records, ["host"], span=100, range_start=0, range_end=400)

    times = sorted({r["_time"] for r in result.records}, key=float)
    assert times == ["0", "100", "200", "300", "400"]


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
