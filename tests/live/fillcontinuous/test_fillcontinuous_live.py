"""Live tests for fillcontinuous on a real Splunk instance.

The unit suite proves the algorithm; these prove the packaged command is
registered, runs under splunkd's Python, and returns what the README promises.
Input is synthesised with makeresults, so no index or seed data is needed.
"""

import contextlib
import re
import time
import urllib.parse
from pathlib import Path

import pytest

from splk.rest import SplunkError

APP = "fillcontinuous"

# 2026-01-01T00:00:00Z. Fixed so expected rows are exact.
T0 = 1767225600

# Three sparse rows, the README's example shape:
#   web01 @ T0, web02 @ T0, web01 @ T0+2h
# A complete 1h grid over two hosts and three buckets is six rows.
SPARSE = (
    "| makeresults count=3 "
    "| streamstats count as n "
    "| eval _time=%d + if(n==3, 7200, 0), host=if(n==2, \"web02\", \"web01\"), count=n*10 "
    "| table _time host count" % T0
)


def _grid(rows):
    """Map (epoch, host) -> row, with epoch as int. Fails on duplicates."""
    grid = {}
    for row in rows:
        key = (int(float(row["epoch"])), row["host"])
        assert key not in grid, "duplicate row for %s" % (key,)
        grid[key] = row
    return grid


def test_app_installed_at_repo_version(splunk, expected_version):
    """The deploy stage put the version from app.conf on the instance."""
    info = splunk.app_info(APP)
    assert info is not None, "%s is not installed on the target" % APP
    assert info.get("version") == expected_version(APP)


@pytest.mark.parametrize("command", ["fillcontinuous", "fillgaps"])
def test_fills_every_bucket_for_every_host(search, command):
    """Both the command and its alias produce the full host x bucket grid."""
    rows = search(SPARSE + " | %s span=1h by host | eval epoch=_time | table epoch host count" % command)
    grid = _grid(rows)

    expected_keys = {(T0 + h * 3600, host) for h in range(3) for host in ("web01", "web02")}
    assert set(grid) == expected_keys

    # Real rows keep their values; synthesised rows get the default fillvalue 0.
    assert grid[(T0, "web01")]["count"] == "10"
    assert grid[(T0, "web02")]["count"] == "20"
    assert grid[(T0 + 7200, "web01")]["count"] == "30"
    for key in expected_keys - {(T0, "web01"), (T0, "web02"), (T0 + 7200, "web01")}:
        assert grid[key]["count"] == "0", key


def test_marker_flags_only_synthesised_rows(search):
    """marker=<field> is 1 on manufactured rows and 0 on real ones."""
    rows = search(SPARSE + " | fillcontinuous span=1h marker=was_filled by host"
                           " | eval epoch=_time | table epoch host count was_filled")
    flags = {key: row["was_filled"] for key, row in _grid(rows).items()}
    real = {(T0, "web01"), (T0, "web02"), (T0 + 7200, "web01")}
    assert {k for k, v in flags.items() if v == "0"} == real
    assert sum(1 for v in flags.values() if v == "1") == 3


def test_marker_naming_a_group_by_field_is_refused(splunk):
    """marker=host used to turn every host into 0 or 1 and merge the series."""
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h marker=host by host")
    assert "marker=host" in text, text
    assert "group-by" in text, text
    assert "Traceback" not in text, text


def test_marker_naming_an_existing_field_is_refused(splunk):
    """marker=count used to replace every real count with 0."""
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h marker=count by host")
    assert "marker=count" in text, text
    assert "already have" in text, text
    assert "Traceback" not in text, text


@pytest.mark.parametrize("name", ["_time", "_span", "__mv_host"])
def test_marker_naming_a_field_the_command_or_sdk_uses_is_refused(splunk, name):
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h marker=%s by host" % name)
    assert "marker=" + name in text, text
    assert "Traceback" not in text, text


def test_real_rows_keep_internal_fields_when_a_filled_row_comes_first(search):
    """_raw and a user _ field survive when a synthesised row is written first.

    host b at T0 and host a at T0+2h: the first row out is the synthesised
    (T0, a). splunklib fixes the output columns from the first record, so the
    command must register every field name up front.
    """
    rows = search(
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 7200, 0), host=if(n==1, \"b\", \"a\"), "
        "_raw=\"event \".n, _extra=\"x\".n "
        "| fields - n "
        "| fillcontinuous span=1h by host "
        "| eval epoch=_time, raw=_raw, extra=_extra "
        "| table epoch host raw extra" % T0
    )
    grid = _grid(rows)
    assert len(grid) == 6

    assert grid[(T0, "b")]["raw"] == "event 1"
    assert grid[(T0, "b")]["extra"] == "x1"
    assert grid[(T0 + 7200, "a")]["raw"] == "event 2"
    assert grid[(T0 + 7200, "a")]["extra"] == "x2"

    for key in set(grid) - {(T0, "b"), (T0 + 7200, "a")}:
        assert not grid[key].get("raw"), key
        assert not grid[key].get("extra"), key


def test_internal_fields_survive_a_multi_chunk_result(search):
    """150,000 rows (several input chunks) with a synthesised row first.

    Series aaa has a row only at T0+1h, so (T0, aaa) is synthesised and sorts
    first. Every other host has two rows, one in each hour, except h75000, which
    has T0 only, so (T0+1h, h75000) is the second synthesised row. 150,000 real
    rows plus 2 synthesised ones make 150,002.
    """
    rows = search(
        "| makeresults count=50000 | eval k=mvrange(0,3) | mvexpand k "
        "| streamstats count as n "
        "| eval _time=%d + 3600*(n%%2), host=if(n==1, \"aaa\", \"h\".floor(n/2)), "
        "_raw=\"event \".n, _extra=\"x\".n "
        "| fields - n k "
        "| fillcontinuous span=1h by host "
        "| eval raw=_raw, extra=_extra "
        "| stats count count(raw) as with_raw count(extra) as with_extra" % T0
    )
    assert len(rows) == 1
    # Pre-fix on the dev target: with_raw=0 and with_extra=0.
    assert rows[0]["count"] == "150002"
    assert rows[0]["with_raw"] == "150000"
    assert rows[0]["with_extra"] == "150000"


def _acls(client):
    """ACL of each command stanza and of the app itself, keyed by a label."""
    acls = {}
    for name in ("fillcontinuous", "fillgaps"):
        path = "/servicesNS/nobody/%s/configs/conf-commands/%s" % (APP, urllib.parse.quote(name, safe=""))
        acls["commands/" + name] = client.request("GET", path)["entry"][0]["acl"]
    path = "/services/apps/local/%s" % urllib.parse.quote(APP, safe="")
    acls["app"] = client.request("GET", path)["entry"][0]["acl"]
    return acls


def test_only_admins_can_write_the_commands(splunk):
    """The README says only admin and sc_admin can change the command stanzas.

    Everyone can still read them and the command stays exported system-wide.
    """
    for label, acl in _acls(splunk).items():
        assert set(acl["perms"]["write"]) == {"admin", "sc_admin"}, label
        assert acl["perms"]["read"] == ["*"], label
        assert acl["sharing"] == "global", label


def test_power_user_cannot_write_the_commands(splunk, sandbox):
    """A power user sees the stanzas as read-only but can still run the command.

    Read-only on purpose: a write that succeeded would create local.meta on
    the target, which the sandbox guard does not snapshot.
    """
    user, password = sandbox.create_user(roles=["power"], label="fillcontinuous_power")
    as_power = splunk.as_user(user, password)
    for label, acl in _acls(as_power).items():
        assert acl["can_write"] is False, (label, acl["can_write"])
    # The README's example shape: three sparse rows fill to a 2 x 3 grid.
    rows = as_power.oneshot(SPARSE + " | fillcontinuous span=1h by host")
    assert len(rows) == 6


# ---------------------------------------------------------------------------
# Daylight saving
# ---------------------------------------------------------------------------

# Europe/London leaves summer time on 2026-10-25, so that local day is 25 hours.
# Local midnights, as `bin _time span=1d` returned them for a London user:
# 24 Oct 1792796400 (+0100), 25 Oct 1792882800 (+0100), 26 Oct 1792972800 (+0000),
# 27 Oct 1793059200 (+0000).
LONDON_DAYS = {24: 1792796400, 25: 1792882800, 26: 1792972800, 27: 1793059200}


def test_a_25_hour_day_gets_no_extra_row_and_the_next_missing_day_lands_on_local_midnight(
        splunk, sandbox):
    """No row an hour before a real day, and a missing day sits on local midnight.

    Nothing has data on the 26th. The binning timezone is the signed-in user's,
    so the user's tz is set rather than relying on the admin's, which can be any zone.
    """
    user, password = sandbox.create_user(
        roles=["user"], label="fillcontinuous_tz", tz="Europe/London")
    as_london = splunk.as_user(user, password)

    # (day, host): web01 on 24, 25 and 27; web02 on 24 and 27. Noon, so bin has work to do.
    points = [(24, "web01"), (25, "web01"), (27, "web01"), (24, "web02"), (27, "web02")]
    cases = ", ".join('n==%d, %d' % (i + 1, LONDON_DAYS[day] + 12 * 3600)
                      for i, (day, _) in enumerate(points))
    hosts = ", ".join('n==%d, "%s"' % (i + 1, host) for i, (_, host) in enumerate(points))
    spl = (
        "| makeresults count=%d | streamstats count as n "
        "| eval _time=case(%s), host=case(%s) "
        "| bin _time span=1d | stats count by _time, host "
        "| fillcontinuous span=1d by host "
        '| eval epoch=_time, local=strftime(_time, "%%H:%%M") '
        "| table epoch host count local" % (len(points), cases, hosts)
    )
    rows = as_london.oneshot(spl, earliest="0", latest="+10y")

    grid = _grid(rows)
    assert len(rows) == 8, rows          # 4 local days x 2 hosts, nothing extra
    assert {epoch for epoch, _ in grid} == set(LONDON_DAYS.values())
    assert {row["local"] for row in rows} == {"00:00"}
    assert grid[(LONDON_DAYS[26], "web01")]["count"] == "0"
    assert grid[(LONDON_DAYS[25], "web02")]["count"] == "0"
    assert grid[(LONDON_DAYS[26], "web02")]["count"] == "0"
    assert grid[(LONDON_DAYS[25], "web01")]["count"] == "1"


# ---------------------------------------------------------------------------
# Day buckets on the search user's local midnight (item 250)
# ---------------------------------------------------------------------------

# Local midnights of Europe/London, as `bin _time span=1d` returned them for a London
# user. The clocks went forward at 01:00 UTC on 29 Mar 2026 and back at 01:00 UTC on
# 25 Oct 2026.
LONDON_MIDNIGHT = {
    ("oct", 22): 1792623600, ("oct", 23): 1792710000, ("oct", 24): 1792796400,
    ("oct", 25): 1792882800, ("oct", 26): 1792972800, ("oct", 27): 1793059200,
    ("oct", 28): 1793145600,
    ("mar", 27): 1774569600, ("mar", 28): 1774656000, ("mar", 29): 1774742400,
    ("mar", 30): 1774825200, ("mar", 31): 1774911600,
}


def _london(splunk, sandbox):
    user, password = sandbox.create_user(
        roles=["user"], label="fillcontinuous_tz", tz="Europe/London")
    return splunk.as_user(user, password)


def _binned_days(midnights, extra=""):
    """SPL: one `web01` row at noon of each given local midnight, binned by day."""
    cases = ", ".join("n==%d, %d" % (i + 1, midnight + 12 * 3600)
                      for i, midnight in enumerate(midnights))
    return (
        "| makeresults count=%d | streamstats count as n "
        "| eval _time=case(%s), host=\"web01\" "
        "| bin _time span=1d | stats count by _time, host "
        "| fillcontinuous span=1d %s by host "
        '| eval epoch=_time, local=strftime(_time, "%%H:%%M") '
        "| table epoch host count local" % (len(midnights), cases, extra)
    )


START_NOTE = (
    "fillcontinuous start=earliest: the search has no earliest time, so filling starts at "
    "the first bucket with data. To fill further back, give the search an earliest time "
    "(for tstats or mstats, earliest= in the where clause).")
END_NOTE = (
    "fillcontinuous end=latest: the search has no latest time, so filling ends at the last "
    "bucket with data. To fill further on, give the search a latest time (for tstats or "
    "mstats, latest= in the where clause).")


def _epochs(rows):
    return [int(row["epoch"]) for row in rows]


def test_end_extension_across_the_clocks_going_back_stays_on_local_midnight(splunk, sandbox):
    """Real rows 23 and 24 Oct, end= 28 Oct: 25 to 27 Oct all sit on 00:00.

    Before item 250 the rows for 26 to 28 Oct came out at 23:00 the day before. end= is
    exclusive (item 268), so 28 Oct 00:00 itself is not a bucket of the window.
    """
    rows = _london(splunk, sandbox).oneshot(
        _binned_days([LONDON_MIDNIGHT[("oct", 23)], LONDON_MIDNIGHT[("oct", 24)]],
                     "end=%d" % LONDON_MIDNIGHT[("oct", 28)]),
        earliest="0", latest="+10y")
    assert _epochs(rows) == [LONDON_MIDNIGHT[("oct", d)] for d in range(23, 28)], rows
    assert {row["local"] for row in rows} == {"00:00"}
    assert [row["count"] for row in rows] == ["1", "1", "0", "0", "0"]


def test_start_extension_across_the_clocks_going_forward_stays_on_local_midnight(splunk, sandbox):
    """Real rows 30 and 31 Mar, start= 27 Mar: 27, 28 and 29 Mar sit on 00:00.

    Before the change the command stepped 86400 s back from the 30th, so it
    returned 23:00 on the 27th and 28th and nothing at all for 27 Mar 00:00.
    """
    rows = _london(splunk, sandbox).oneshot(
        _binned_days([LONDON_MIDNIGHT[("mar", 30)], LONDON_MIDNIGHT[("mar", 31)]],
                     "start=%d" % LONDON_MIDNIGHT[("mar", 27)]),
        earliest="0", latest="+10y")
    assert _epochs(rows) == [LONDON_MIDNIGHT[("mar", d)] for d in range(27, 32)], rows
    assert {row["local"] for row in rows} == {"00:00"}


def test_a_run_of_missing_days_across_the_change_is_every_local_midnight_once(splunk, sandbox):
    """Real rows 22 and 28 Oct only: 23 to 27 Oct are filled, the 25th at 1792882800."""
    rows = _london(splunk, sandbox).oneshot(
        _binned_days([LONDON_MIDNIGHT[("oct", 22)], LONDON_MIDNIGHT[("oct", 28)]]),
        earliest="0", latest="+10y")
    assert _epochs(rows) == [LONDON_MIDNIGHT[("oct", d)] for d in range(22, 29)], rows
    assert {row["local"] for row in rows} == {"00:00"}


def test_weekly_buckets_across_the_change_keep_their_local_midnight(splunk, sandbox):
    """`bin span=1w` for a London user: the filled weeks share the real rows' weekday and 00:00.

    Rows at noon on Thu 22 Oct and Thu 12 Nov 2026 (three weeks apart, the clocks
    going back in between) make four weekly buckets, two of them filled.
    """
    first = LONDON_MIDNIGHT[("oct", 22)] + 12 * 3600
    last = first + 21 * 86400 + 3600
    spl = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=if(n==1, %d, %d), host=\"web01\" "
        "| bin _time span=1w | stats count by _time, host "
        "| fillcontinuous span=1w by host "
        '| eval epoch=_time, local=strftime(_time, "%%a %%H:%%M") '
        "| table epoch host count local" % (first, last)
    )
    rows = _london(splunk, sandbox).oneshot(spl, earliest="0", latest="+10y")
    assert len(rows) == 4, rows
    assert [row["count"] for row in rows] == ["1", "0", "0", "1"], rows
    assert len({row["local"] for row in rows}) == 1, rows
    assert rows[0]["local"].endswith("00:00"), rows


def test_a_utc_user_still_gets_exact_86400_second_steps(splunk, sandbox):
    """The user's tz is set to UTC, not taken from the admin's, which can be any zone."""
    user, password = sandbox.create_user(
        roles=["user"], label="fillcontinuous_utc", tz="UTC")
    rows = splunk.as_user(user, password).oneshot(
        _binned_days([T0, T0 + 86400], "end=%d" % (T0 + 4 * 86400)),
        earliest="0", latest="+10y")
    # end= is exclusive: T0 + 4 days is the end, not a bucket.
    assert _epochs(rows) == [T0 + i * 86400 for i in range(4)], rows
    assert {row["local"] for row in rows} == {"00:00"}


def test_rows_binned_in_utc_days_keep_fixed_steps_for_a_london_user(splunk, sandbox):
    """Rows already on UTC midnight (a summary index written in UTC, say), read as London.

    The rows sit 24 h apart across the clocks going back, so they do not follow
    London's days, and the filled rows stay on UTC midnight with them rather than
    moving to 01:00 UTC after the change.
    """
    utc_midnights = [1792454400 + i * 86400 for i in range(11)]  # 20 to 30 Oct 2026
    spl = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=if(n==1, %d, %d), host=\"web01\", count=1 "
        "| fillcontinuous span=1d end=%d by host "
        "| eval epoch=_time | table epoch host count"
        % (utc_midnights[0], utc_midnights[7], utc_midnights[10])
    )
    rows = _london(splunk, sandbox).oneshot(spl, earliest="0", latest="+10y")
    assert _epochs(rows) == utc_midnights[:10], rows


def test_a_sub_day_span_is_unchanged_for_a_london_user(splunk, sandbox):
    """12 h buckets across the clocks going back keep their exact span."""
    start = LONDON_MIDNIGHT[("oct", 24)]
    spl = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=if(n==1, %d, %d), host=\"web01\" "
        "| bin _time span=12h | stats count by _time, host "
        "| fillcontinuous span=12h end=%d by host "
        "| eval epoch=_time | table epoch host count"
        % (start, start + 3 * 86400, start + 4 * 86400)
    )
    rows = _london(splunk, sandbox).oneshot(spl, earliest="0", latest="+10y")
    epochs = _epochs(rows)
    assert {b - a for a, b in zip(epochs, epochs[1:])} == {43200}, rows


@pytest.mark.parametrize("zone,epochs", [
    ("Europe/London", [1792796400, 1792889999, 1792890000, 1774746000 - 1, 1774746000, 1910000000]),
    ("Australia/Sydney", [1767225600, 1775318400 - 1, 1775318400, 1782864000, 1791043200]),
])
def test_the_searchs_timezone_string_reads_like_the_offsets_splunk_uses(splunk, sandbox, zone, epochs):
    """Guards the capture the parser is built on: splunkd's own `_tz` for that user.

    The offset the parser reads from the string must equal what splunkd's
    strftime prints for the same epoch, on both sides of a change.
    """
    from fillcontinuous_core import parse_splunk_tz

    user, password = sandbox.create_user(
        roles=["user"], label="fillcontinuous_tzstring", tz=zone)
    client = splunk.as_user(user, password)

    info = client.oneshot("| inputcsv dispatch=true info.csv | table _tz",
                          earliest="0", latest="+10y")
    assert len(info) == 1 and info[0]["_tz"].startswith("### SERIALIZED TIMEZONE FORMAT 1.0;")
    offset = parse_splunk_tz(info[0]["_tz"])
    assert offset is not None

    cases = ", ".join("n==%d, %d" % (i + 1, value) for i, value in enumerate(epochs))
    rows = client.oneshot(
        "| makeresults count=%d | streamstats count as n | eval _time=case(%s) "
        '| eval epoch=_time, zone=strftime(_time, "%%z") | table epoch zone'
        % (len(epochs), cases), earliest="0", latest="+10y")
    assert len(rows) == len(epochs)
    for row in rows:
        sign = -1 if row["zone"][0] == "-" else 1
        seconds = sign * (int(row["zone"][1:3]) * 3600 + int(row["zone"][3:5]) * 60)
        assert offset(int(row["epoch"])) == seconds, row


# ---------------------------------------------------------------------------
# A span left out across a clock change (item 377)
# ---------------------------------------------------------------------------

# More London midnights: Mondays around the clocks going forward on 29 Mar 2026, and
# 29 Oct 2026.
LONDON_MONDAY = {("mar", 16): 1773619200, ("mar", 23): 1774224000,
                 ("apr", 6): 1775430000, ("apr", 13): 1776034800,
                 ("apr", 20): 1776639600}
LONDON_OCT_29 = 1793232000


def _left_out_and_given(splunk, rows_spl, tz, span):
    """The rows of ``| fillcontinuous`` with no span, which must be those of span=.

    Returns ``(rows, message text)`` of the search that left the span out.
    """
    found = []
    for options in ("", "span=" + span):
        body = _run(splunk, rows_spl + " | fillcontinuous %s marker=was_filled by host"
                    " | eval epoch=_time | table epoch host count was_filled" % options,
                    tz=tz)
        rows = [(int(float(r["epoch"])), r.get("count"), r["was_filled"])
                for r in body.get("results", [])]
        found.append((rows, _texts(body)))
    assert found[0][0] == found[1][0], found
    return found[0]


def _rows_at(times):
    """SPL: one `web01` row at each epoch."""
    cases = ", ".join("n==%d, %d" % (i + 1, moment) for i, moment in enumerate(times))
    return ("| makeresults count=%d | streamstats count as n "
            "| eval _time=case(%s), host=\"web01\", count=1 | table _time host count"
            % (len(times), cases))


def test_daily_rows_around_the_23_hour_day_get_no_extra_row_without_a_span(splunk):
    """Hourly events over 28, 29 and 30 March, binned by day: a row of 28 March
    23:00 was added, with advice to bin at span=23h."""
    spl = ("| makeresults count=71 | streamstats count as n "
           "| eval _time=%d + 3600*(n-1), host=\"web01\" "
           "| bin _time span=1d | stats count by _time, host" % LONDON_MIDNIGHT[("mar", 28)])
    rows, text = _left_out_and_given(splunk, spl, "Europe/London", "1d")
    assert rows == [(LONDON_MIDNIGHT[("mar", 28)], "24", "0"),
                    (LONDON_MIDNIGHT[("mar", 29)], "23", "0"),
                    (LONDON_MIDNIGHT[("mar", 30)], "24", "0")], rows
    assert "not a whole number" not in text, text


def test_weekly_rows_over_the_short_week_are_filled_on_midnight_without_a_span(splunk):
    spl = _rows_at([LONDON_MONDAY[("mar", 16)], LONDON_MONDAY[("mar", 23)],
                    LONDON_MIDNIGHT[("mar", 30)], LONDON_MONDAY[("apr", 20)]])
    rows, text = _left_out_and_given(splunk, spl, "Europe/London", "1w")
    assert [epoch for epoch, _, filled in rows if filled == "1"] == [
        LONDON_MONDAY[("apr", 6)], LONDON_MONDAY[("apr", 13)]], rows
    assert "not a whole number" not in text, text


def test_daily_rows_around_the_25_hour_day_are_filled_on_midnight_without_a_span(splunk):
    spl = _rows_at([LONDON_MIDNIGHT[("oct", 25)], LONDON_MIDNIGHT[("oct", 26)], LONDON_OCT_29])
    rows, text = _left_out_and_given(splunk, spl, "Europe/London", "1d")
    assert [epoch for epoch, _, filled in rows if filled == "1"] == [
        LONDON_MIDNIGHT[("oct", 27)], LONDON_MIDNIGHT[("oct", 28)]], rows
    assert "not a whole number" not in text, text


def test_utc_days_read_in_london_stay_utc_days_without_a_span(splunk):
    # UTC midnights of 20, 21, 23, 24, 26 and 27 October; the clocks go back on the 25th.
    days = {d: 1792454400 + (d - 20) * 86400 for d in range(20, 28)}
    spl = _rows_at([days[d] for d in (20, 21, 23, 24, 26, 27)])
    rows, _ = _left_out_and_given(splunk, spl, "Europe/London", "1d")
    assert [epoch for epoch, _, filled in rows if filled == "1"] == [days[22], days[25]], rows


def test_days_around_a_skipped_midnight_get_no_extra_row_without_a_span(splunk):
    """Cairo's clocks go forward at midnight on 24 April 2026, so bin labels that
    day 01:00 and the next row is 23 hours later, on the wall clock too."""
    # Noon in UTC of 23, 24 and 25 April, so bin has work to do.
    spl = ("| makeresults count=3 | streamstats count as n "
           "| eval _time=1776945600 + 86400*(n-1), host=\"web01\" "
           "| bin _time span=1d | stats count by _time, host")
    body = _run(splunk, spl + " | fillcontinuous by host | eval epoch=_time"
                " | table epoch host count", tz="Africa/Cairo")
    assert [(int(r["epoch"]), r["count"]) for r in body.get("results", [])] == [
        (1776895200, "1"), (1776981600, "1"), (1777064400, "1")], body
    assert "not a whole number" not in _texts(body), body


# The labels `bin _time span=1d` gives around a clock change at midnight. Cairo
# goes forward at midnight on 24 April 2026 and Santiago on 6 September, so those
# days start at 01:00; the Azores have two midnights on 25 October.
CAIRO_DAY = {23: 1776895200, 24: 1776981600, 25: 1777064400, 26: 1777150800,
             27: 1777237200, 28: 1777323600}
SANTIAGO_DAY = {5: 1788580800, 6: 1788667200, 7: 1788750000, 8: 1788836400,
                9: 1788922800}
AZORES_DAY = {24: 1792800000, 25: 1792890000, 26: 1792976400}


def _noons_binned(days, wanted):
    """SPL: one `web01` row at noon of each wanted day, binned by day."""
    return (_rows_at([days[d] + 12 * 3600 for d in wanted])
            + " | bin _time span=1d | stats count by _time, host")


def _filled_days(splunk, spl, tz, options=""):
    """(epoch, was filled) of each row of ``| fillcontinuous span=1d``."""
    body = _run(splunk, spl + " | fillcontinuous span=1d %s marker=was_filled by host"
                " | eval epoch=_time | table epoch was_filled" % options, tz=tz)
    assert "not a whole number" not in _texts(body), body
    return [(int(r["epoch"]), r["was_filled"]) for r in body.get("results", [])]


def test_missing_days_after_a_skipped_midnight_are_filled_where_bin_puts_them(splunk):
    """A real row on the short day used to put 25 and 26 April at 01:00."""
    # bin's own labels for a run of days with none missing.
    complete = _run(splunk, _noons_binned(CAIRO_DAY, range(23, 29))
                    + " | eval epoch=_time | table epoch", tz="Africa/Cairo")
    labels = [int(r["epoch"]) for r in complete.get("results", [])]
    assert labels == [CAIRO_DAY[d] for d in range(23, 29)], complete

    rows, text = _left_out_and_given(splunk, _noons_binned(CAIRO_DAY, (23, 24, 27)),
                                     "Africa/Cairo", "1d")
    assert [(epoch, filled) for epoch, _, filled in rows] == [
        (CAIRO_DAY[23], "0"), (CAIRO_DAY[24], "0"), (CAIRO_DAY[25], "1"),
        (CAIRO_DAY[26], "1"), (CAIRO_DAY[27], "0")], rows
    assert "not a whole number" not in text, text


def test_end_from_a_row_on_the_short_day_adds_midnights(splunk):
    assert _filled_days(splunk, _noons_binned(CAIRO_DAY, (23, 24)), "Africa/Cairo",
                        "end=%d" % CAIRO_DAY[28]) == [
        (CAIRO_DAY[23], "0"), (CAIRO_DAY[24], "0"), (CAIRO_DAY[25], "1"),
        (CAIRO_DAY[26], "1"), (CAIRO_DAY[27], "1")]


def test_rows_kept_at_one_in_the_morning_are_filled_there_around_a_skipped_midnight(splunk):
    """01:00 on 24 April is the moment Cairo's clocks change, but these rows are
    at 01:00 every day, so the filled ones are too."""
    # The short day's row is its first moment; every other day's is an hour in.
    at_one = {d: CAIRO_DAY[d] + (0 if d == 24 else 3600) for d in CAIRO_DAY}
    rows = _rows_at([at_one[23], at_one[24]])
    expected = [(at_one[23], "0"), (at_one[24], "0"), (at_one[25], "1"),
                (at_one[26], "1"), (at_one[27], "1")]
    assert _filled_days(splunk, rows, "Africa/Cairo", "end=%d" % at_one[28]) == expected
    # A row on the short day alone is read as midnight.
    assert _filled_days(splunk, _rows_at([at_one[24]]), "Africa/Cairo",
                        "end=%d" % CAIRO_DAY[27]) == [
        (CAIRO_DAY[24], "0"), (CAIRO_DAY[25], "1"), (CAIRO_DAY[26], "1")]


def test_santiago_days_after_a_skipped_midnight_are_filled_on_midnight(splunk):
    assert _filled_days(splunk, _noons_binned(SANTIAGO_DAY, (5, 6, 9)),
                        "America/Santiago") == [
        (SANTIAGO_DAY[5], "0"), (SANTIAGO_DAY[6], "0"), (SANTIAGO_DAY[7], "1"),
        (SANTIAGO_DAY[8], "1"), (SANTIAGO_DAY[9], "0")]


def test_a_day_with_two_midnights_is_filled_at_the_second(splunk):
    """The Azores' clocks go back over midnight on 25 October 2026; bin labels
    the day with the second 00:00, and the command used to take the first."""
    assert _filled_days(splunk, _noons_binned(AZORES_DAY, (24, 26)), "Atlantic/Azores") == [
        (AZORES_DAY[24], "0"), (AZORES_DAY[25], "1"), (AZORES_DAY[26], "0")]
    # A start between the two midnights: the 25th overlaps it, the 24th does not.
    assert _filled_days(splunk, _noons_binned(AZORES_DAY, (26,)), "Atlantic/Azores",
                        "start=%d" % (AZORES_DAY[25] - 1800)) == [
        (AZORES_DAY[25], "1"), (AZORES_DAY[26], "0")]


# ---------------------------------------------------------------------------
# The bucket-limit error
# ---------------------------------------------------------------------------

def _refusal(splunk, spl, tz=None):
    """(the error text a user sees, the rows returned) for a search that fails.

    A runtime error from a search command arrives either as an HTTP error
    (the text is in the exception, and no rows) or as a normal response whose
    ``messages`` carry it beside its ``results``; both are folded into one
    string so the test asserts on what the user reads, not on the transport.
    """
    try:
        body = _run(splunk, spl, earliest="-24h", latest="now", tz=tz)
    except SplunkError as exc:
        return "%s %s" % (exc, exc.body or ""), []
    text = " ".join(m.get("text", "") for m in body.get("messages", []))
    return text, body.get("results", [])


def _error_text(splunk, spl):
    """The error text a user sees when a search fails, however splunkd reports it."""
    return _refusal(splunk, spl)[0]


def _command_message(text):
    """The command's own words, without the prefix splunkd puts in front of them."""
    prefix = "Error in 'fillcontinuous' command: "
    assert prefix in text, text
    return text.split(prefix, 1)[1]


# ---------------------------------------------------------------------------
# Calendar spans: months, quarters and years on local midnights (#435)
# ---------------------------------------------------------------------------
# Every search passes tz=, and the expected buckets are Splunk's own, from
# bin or timechart in the same zone.

# 00:00 UTC on 1 December 2024, 1 January 2026 and 1 December 2026.
DEC_2024, JAN_2026, DEC_2026 = 1733011200, 1767225600, 1796083200
SHOWN = " | eval epoch=_time, width=_span, day=strftime(_time, \"%F %T\") | table day epoch width v"


def _events_on(*dated):
    """One event of host a at noon on each ``(day, v)``, in the search's zone."""
    days = ", ".join("n==%d, \"%s 12:00\"" % (n, day) for n, (day, _) in enumerate(dated, 1))
    values = ", ".join("n==%d, %d" % (n, v) for n, (_, v) in enumerate(dated, 1))
    return ("| makeresults count=%d | streamstats count as n "
            "| eval _time=strptime(case(%s), \"%%F %%H:%%M\"), v=case(%s), host=\"a\" "
            "| table _time host v" % (len(dated), days, values))


def _filled(events, span, options=""):
    # stats leaves no _span to be seen, so one is set here: a filled row must
    # then carry the length of its own bucket, and a real row keeps the 1.
    return ("%s | bin _time span=%s | stats avg(v) as v by _time host | eval _span=1 "
            "| fillcontinuous span=%s fillvalue=\"\" %s by host" % (events, span, span, options))


def _same_buckets_as_timechart(rows, chart):
    assert [(r["day"], float(r["epoch"])) for r in rows] == [
        (r["day"], float(r["epoch"])) for r in chart], (rows, chart)
    # timechart leaves _span out of some last buckets; where it gives one, the
    # row we filled has the same.
    assert all(int(float(r["width"])) == 1 for r in rows if r.get("v")), rows
    widths = [(r["width"], c["width"]) for r, c in zip(rows, chart)
              if not r.get("v") and c.get("width")]
    assert widths and all(int(float(a)) == int(float(b)) for a, b in widths), widths


def _values(rows):
    return [float(r["v"]) if r.get("v") else None for r in rows]


def test_monthly_averages_keep_their_value_and_missing_months_are_empty(splunk):
    """London, over both clock changes: the case #429's by-day route got wrong."""
    events = _events_on(("2026-01-10", 80), ("2026-01-20", 120), ("2026-02-05", 7),
                        ("2026-04-06", 30), ("2026-11-09", 40))
    window = {"earliest": str(JAN_2026), "latest": str(DEC_2026), "tz": "Europe/London"}
    rows = splunk.oneshot(_filled(events, "1mon") + SHOWN, **window)
    chart = splunk.oneshot(
        events + " | timechart span=1mon avg(v) as v" + SHOWN, earliest=str(JAN_2026),
        latest=str(1794182400 + 86400), tz="Europe/London")
    _same_buckets_as_timechart(rows, chart)
    assert [r["day"] for r in rows] == [
        "2026-%02d-01 00:00:00" % month for month in range(1, 12)], rows
    assert _values(rows) == [100, 7, None, 30, None, None, None, None, None, None, 40], rows


@pytest.mark.parametrize("span", ["1q", "2mon", "12mon"])
def test_quarters_in_a_range_that_begins_in_december_match_timechart(splunk, span):
    events = _events_on(("2025-02-05", 1), ("2025-08-09", 2))
    window = {"earliest": str(DEC_2024), "latest": str(JAN_2026), "tz": "Europe/London"}
    rows = splunk.oneshot(
        _filled(events, span, "start=earliest end=latest") + SHOWN, **window)
    chart = splunk.oneshot(
        events + " | timechart span=%s avg(v) as v" % span + SHOWN, **window)
    _same_buckets_as_timechart(rows, chart)
    if span == "1q":
        assert [r["day"][:10] for r in rows] == [
            "2024-12-01", "2025-03-01", "2025-06-01", "2025-09-01", "2025-12-01"], rows


@pytest.mark.parametrize("zone,span,days,window", [
    # India's clocks no longer change.
    ("Asia/Kolkata", "1mon", ("2026-01-10", "2026-04-12"), (JAN_2026 - 86400, 1777507200)),
    ("Europe/London", "2y", ("2019-03-10", "2025-06-12"), (1546300800, JAN_2026)),
    # Paraguay's clocks went forward at midnight on 1 October 2023.
    ("America/Asuncion", "1mon", ("2023-09-10", "2023-11-12"), (1693584000, 1700000000)),
], ids=["kolkata", "two-years", "skipped-first"])
def test_calendar_buckets_match_timechart(splunk, zone, span, days, window):
    events = _events_on((days[0], 1), (days[1], 2))
    times = {"earliest": str(window[0]), "latest": str(window[1]), "tz": zone}
    rows = splunk.oneshot(_filled(events, span, "start=earliest end=latest") + SHOWN, **times)
    chart = splunk.oneshot(
        events + " | timechart span=%s avg(v) as v" % span + SHOWN, **times)
    _same_buckets_as_timechart(rows, chart)
    assert len(rows) > 2, rows
    if zone == "America/Asuncion":
        assert "2023-10-01 01:00:00" in [r["day"] for r in rows], rows


@pytest.mark.parametrize("span", ["13mon", "3q", "9" * 400 + "y", "\u0663" * 60 + "mon"],
                         ids=["13mon", "3q", "400-digits", "arabic-digits"])
def test_a_calendar_span_bin_does_not_make_is_refused_whole(splunk, span):
    text, rows = _refusal(
        splunk, _events_on(("2026-01-10", 1)) + " | fillcontinuous span=%s by host" % span,
        tz="UTC")
    assert rows == [], rows
    text = _command_message(text).rstrip()
    assert len(text.encode("utf-8")) < 256, (len(text), text)
    assert "is not a calendar span Splunk's bin makes." in text, text
    assert text.endswith("or 1 to 70 with y, for example span=1mon."), text


# A unit alone is one of that unit, as in bin and timechart (#520). London over
# the clocks going back, where a d taken as 24 hours would differ.
@pytest.mark.parametrize("unit,days,buckets", [
    ("h", ("2026-10-24", "2026-10-26"), 50),
    ("d", ("2026-10-23", "2026-10-27"), 5),
    ("w", ("2026-10-14", "2026-11-04"), 4),
    ("MON", ("2026-01-10", "2026-04-06"), 4),
])
def test_a_span_that_is_a_unit_alone_fills_like_one_of_it(splunk, unit, days, buckets):
    events = _events_on((days[0], 1), (days[1], 2))
    alone = splunk.oneshot(_filled(events, unit) + SHOWN, tz="Europe/London")
    one = splunk.oneshot(_filled(events, "1" + unit) + SHOWN, tz="Europe/London")
    assert len(one) == buckets, one
    assert alone == one


def test_a_millisecond_span_may_be_a_unit_alone(splunk):
    events = ("| makeresults count=2 | streamstats count as n "
              "| eval _time=%d + if(n==2, 0.005, 0), v=n, host=\"a\" "
              "| table _time host v" % T0)
    alone = splunk.oneshot(_filled(events, "ms") + SHOWN, tz="UTC")
    one = splunk.oneshot(_filled(events, "1ms") + SHOWN, tz="UTC")
    assert len(one) == 6, one
    assert alone == one


# A span with a snap (#524). London over the clocks going forward on Sunday 29
# March 2026. The expected buckets are bin's own, from an event every hour
# between the two that are filled. bin counts the buckets of several days or
# weeks from the search's earliest time, so every search compared has the same.
def _every_hour(first, last):
    return ("| makeresults count=3000 | streamstats count as n "
            "| eval _time=strptime(\"%s 12:00\", \"%%F %%H:%%M\") + (n - 1) * 3600 "
            "| where _time <= strptime(\"%s 12:00\", \"%%F %%H:%%M\")" % (first, last))


def _binned_by_splunk(splunk, first, last, span, window):
    rows = splunk.oneshot(
        _every_hour(first, last) + " | bin _time span=%s | stats count by _time" % span
        + " | eval day=strftime(_time, \"%F %T\") | table day", **window)
    return [row["day"] for row in rows]


@pytest.mark.parametrize("span,first,last", [
    ("1w@w1", "2026-03-17", "2026-04-08"),
    ("2w@w1", "2026-03-03", "2026-04-28"),
    ("1w@w6", "2026-03-17", "2026-04-08"),
    ("1w@week", "2026-03-17", "2026-04-08"),
    ("2d@w2", "2026-03-25", "2026-04-04"),
    ("12h@d", "2026-03-28", "2026-03-30"),
    ("24h@d", "2026-03-27", "2026-04-01"),
    ("1mon@mon", "2026-01-10", "2026-04-06"),
])
def test_a_span_with_a_snap_fills_where_bin_puts_the_buckets(splunk, span, first, last):
    window = {"earliest": str(JAN_2026), "latest": str(DEC_2026), "tz": "Europe/London"}
    said, rows = _warned(
        splunk, _filled(_events_on((first, 1), (last, 2)), span) + SHOWN, **window)
    assert said == [], said
    days = [row["day"] for row in rows]
    assert days == _binned_by_splunk(splunk, first, last, span, window), days
    assert len(days) > 2 and [v for v in _values(rows) if v is not None] == [1, 2], rows
    if span == "1w@w1":
        # Mondays, the one with no event included, each at local midnight.
        assert days == ["2026-03-%d 00:00:00" % d for d in (16, 23, 30)] + [
            "2026-04-06 00:00:00"], days


def test_one_monday_row_is_extended_on_mondays_across_the_clock_change(splunk):
    # 00:00 local on 16 March (GMT) and 14 April (BST).
    window = "start=1773619200 end=1776121200"
    rows = splunk.oneshot(
        _filled(_events_on(("2026-03-31", 5)), "1w@w1", window) + SHOWN, tz="Europe/London")
    assert [row["day"] for row in rows] == [
        "2026-03-16 00:00:00", "2026-03-23 00:00:00", "2026-03-30 00:00:00",
        "2026-04-06 00:00:00", "2026-04-13 00:00:00"], rows
    assert _values(rows) == [None, None, 5, None, None], rows


def test_rows_binned_at_plain_1w_keep_their_day_at_1w_w1_without_a_warning(splunk):
    events = _events_on(("2026-03-18", 1), ("2026-04-08", 2))
    rows_spl = events + " | bin _time span=1w | stats sum(v) as v by _time host"
    # From 00:00 on Wednesday 18 March 2026, so that bin's plain weeks begin on
    # Wednesdays whatever day the test runs on.
    window = {"earliest": "1773792000", "latest": str(DEC_2026), "tz": "Europe/London"}
    plain = _warned(splunk, rows_spl + " | fillcontinuous span=1w by host" + SHOWN, **window)
    snapped = _warned(
        splunk, rows_spl + " | fillcontinuous span=1w@w1 by host" + SHOWN, **window)
    assert snapped == plain and snapped[0] == [], (snapped, plain)
    assert [row["day"] for row in snapped[1]] == [
        "2026-03-18 00:00:00", "2026-03-25 00:00:00", "2026-04-01 00:00:00",
        "2026-04-08 00:00:00"], snapped


@pytest.mark.parametrize("span", ["1w@w1+6h", "1w@mon"])
def test_a_snap_the_command_does_not_take_is_refused_whole(splunk, span):
    text, rows = _refusal(
        splunk, _events_on(("2026-03-17", 1)) + " | fillcontinuous span=%s by host" % span,
        tz="Europe/London")
    assert rows == [], rows
    assert _command_message(text).rstrip() == (
        "Could not read span '%s'. After the @, a span in weeks takes w or a day from w0 "
        "(Sunday) to w6 (Saturday), with no offset. Or give the span without the @ part."
        % span), text


def test_the_bin_advice_for_a_span_with_a_snap_keeps_the_mondays(splunk):
    events = _events_on(("2026-03-16", 1), ("2026-03-25", 2), ("2026-04-08", 3))
    said, _ = _warned(
        splunk, events + " | bin _time span=1d | stats sum(v) as v by _time host "
        "| fillcontinuous span=1w@w1 by host", "Europe/London")
    assert len(said) == 1, said
    advised = re.search(r"Run bin _time span=(\S+) before stats", said[0])
    assert advised and advised.group(1) == "1w@w1", said
    said, rows = _warned(
        splunk, events + " | bin _time span=%s | stats sum(v) as v by _time host "
        "| fillcontinuous span=1w@w1 by host" % advised.group(1) + SHOWN, "Europe/London")
    assert said == [] and [(row["day"], row["v"]) for row in rows] == [
        ("2026-03-16 00:00:00", "1"), ("2026-03-23 00:00:00", "2"),
        ("2026-03-30 00:00:00", "0"), ("2026-04-06 00:00:00", "3")], (said, rows)


def test_a_span_that_is_no_unit_is_refused_with_the_units_listed(splunk):
    text, rows = _refusal(splunk, SPARSE + " | fillcontinuous span=abc by host")
    assert rows == [], rows
    assert _command_message(text).rstrip() == (
        "Unknown span unit 'abc' in 'abc'. Supported units are us, ms, cs, ds, s, "
        "m (minutes), h, d, w, mon, q and y."), text


def _warned(splunk, spl, tz, earliest="-24h", latest="now"):
    """(the command's warnings and errors, the result rows) of a search that runs."""
    body = _run(splunk, spl, earliest=earliest, latest=latest, tz=tz)
    said = [m.get("text", "") for m in body.get("messages", [])
            if m.get("type") in ("WARN", "ERROR", "FATAL")]
    return said, body.get("results", [])


def test_daily_rows_at_a_monthly_span_are_warned_about_and_not_moved(splunk):
    events = _events_on(("2026-01-02", 1), ("2026-01-03", 2), ("2026-03-05", 3))
    said, rows = _warned(
        splunk, events + " | bin _time span=1d | stats sum(v) as v by _time host "
        "| fillcontinuous span=1mon by host" + SHOWN, "UTC")
    assert [(r["day"][:10], r["v"]) for r in rows] == [
        ("2026-01-02", "1"), ("2026-01-03", "2"), ("2026-02-01", "0"), ("2026-03-05", "3")], rows
    assert len(said) == 1, said
    assert said[0].endswith(
        "fillcontinuous: the real row at _time 1767312000 (2026-01-02 00:00:00 UTC) does "
        "not begin a 1mon bucket in this search's time zone (3 such times), so filled rows "
        "miss it. Run bin _time span=1mon before stats, in this time zone."), said


def _named_span(said):
    """The calendar span the warning's advice names."""
    return re.search(r"rows give span=(\w+), else", said).group(1)


def test_monthly_rows_with_no_span_are_told_span_1mon_and_it_fills_them(splunk):
    events = _events_on(("2026-01-10", 1), ("2026-02-10", 2), ("2026-04-10", 3))
    rows_spl = events + " | bin _time span=1mon | stats sum(v) as v by _time host"
    said, _ = _warned(splunk, rows_spl + " | fillcontinuous by host", "UTC")
    assert len(said) == 1 and said[0].endswith(
        "For monthly rows give span=1mon, else run bin _time span=31d before stats."), said
    said, rows = _warned(
        splunk, rows_spl + " | fillcontinuous span=%s by host" % _named_span(said[0]) + SHOWN,
        "UTC")
    assert said == [] and [r["v"] for r in rows] == ["1", "2", "0", "3"], (said, rows)


@pytest.mark.parametrize("month,earliest,calendar", [
    # 00:00 UTC on 1 January and 1 April 2022: bin's 12mon counts from the month
    # the search's range begins in, so its years need not begin in January.
    ("01", 1640995200, "1y"),
    ("04", 1648771200, "12mon"),
], ids=["january", "april"])
def test_yearly_rows_with_no_span_are_told_a_span_that_fills_them(
        splunk, month, earliest, calendar):
    events = _events_on(("2022-%s-10" % month, 1), ("2023-%s-10" % month, 2),
                        ("2025-%s-10" % month, 3))
    rows_spl = events + " | bin _time span=12mon | stats sum(v) as v by _time host"
    window = {"earliest": str(earliest), "latest": str(DEC_2026), "tz": "UTC"}

    def run(options):
        body = _run(splunk, rows_spl + " | fillcontinuous %s by host" % options + SHOWN, **window)
        said = [m.get("text", "") for m in body.get("messages", [])
                if m.get("type") in ("WARN", "ERROR", "FATAL")]
        return said, body.get("results", [])

    said, _ = run("")
    assert len(said) == 1 and said[0].endswith(
        "For yearly rows give span=%s, else run bin _time span=365d before stats."
        % calendar), said
    said, rows = run("span=" + _named_span(said[0]))
    assert said == [], said
    assert [(r["day"][:10], r["v"]) for r in rows] == [
        ("2022-%s-01" % month, "1"), ("2023-%s-01" % month, "2"),
        ("2024-%s-01" % month, "0"), ("2025-%s-01" % month, "3")], rows


def test_quarterly_rows_from_february_with_no_span_are_told_span_1q_and_it_fills_them(splunk):
    events = _events_on(("2022-02-10", 1), ("2022-05-10", 2), ("2022-11-10", 3))
    rows_spl = events + " | bin _time span=1q | stats sum(v) as v by _time host"
    # 00:00 UTC on 1 February 2022: bin counts quarters from the range's month.
    window = {"earliest": "1643673600", "latest": str(DEC_2024), "tz": "UTC"}

    def run(options):
        body = _run(splunk, rows_spl + " | fillcontinuous %s by host" % options + SHOWN, **window)
        said = [m.get("text", "") for m in body.get("messages", [])
                if m.get("type") in ("WARN", "ERROR", "FATAL")]
        return said, body.get("results", [])

    said, _ = run("")
    assert len(said) == 1 and said[0].endswith(
        "For quarterly rows give span=1q, else run bin _time span=89d before stats."), said
    said, rows = run("span=" + _named_span(said[0]))
    assert said == [], said
    assert [(r["day"][:10], r["v"]) for r in rows] == [
        ("2022-02-01", "1"), ("2022-05-01", "2"), ("2022-08-01", "0"),
        ("2022-11-01", "3")], rows


def test_the_readmes_monthly_average_runs_as_written(splunk):
    readme = Path(__file__).resolve().parents[3] / "apps" / APP / "README.md"
    section = readme.read_text(encoding="utf-8").split("### Months, quarters and years", 1)[1]
    search_text = " ".join(section.split("```spl\n", 1)[1].split("```", 1)[0].split())
    assert search_text.startswith("index=web | bin _time span=1mon"), search_text
    events = _events_on(("2026-01-10", 100), ("2026-01-11", 100), ("2026-04-12", 60))
    rows = splunk.oneshot(
        events + " | rename v as bytes " + search_text[len("index=web "):]
        + " | rename bytes as v" + SHOWN, tz="Europe/London")
    assert [r["day"][:10] for r in rows] == [
        "2026-0%d-01" % month for month in (1, 2, 3, 4)], rows
    assert _values(rows) == [100, None, None, 60], rows


@pytest.mark.parametrize("zone", ["UTC", "Europe/London"])
def test_the_by_day_route_the_no_timezone_refusal_names_gives_every_month(splunk, zone):
    # The refusal cannot be provoked live (Splunk always gives a zone); its
    # advice is quoted in the README, pinned there to the code by a unit test.
    readme = (Path(__file__).resolve().parents[3] / "apps" / APP / "README.md").read_text(
        encoding="utf-8")
    message = readme.split("`fillcontinuous span=1mon needs the search's time zone", 1)[1]
    message = message.split("`", 1)[0]
    advised = message[message.index("| bin _time"):]
    rows = splunk.oneshot(
        _events_on(("2026-01-10", 1), ("2026-04-12", 1), ("2026-06-20", 1))
        + " | bin _time span=1d | stats count by _time host "
        "| fillcontinuous span=1d by host " + advised
        + " | eval day=strftime(_time, \"%F %T\") | table day count", tz=zone)
    assert [(r["day"], r["count"]) for r in rows] == [
        ("2026-0%d-01 00:00:00" % month, count)
        for month, count in enumerate(["1", "0", "0", "1", "0", "1"], 1)], rows


def test_bucket_limit_error_at_the_default_does_not_suggest_raising_maxbuckets(splunk):
    # Two rows 2,000 hours apart at span=1s: 7.2 million buckets, far over 100,000.
    spl = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + n*7200000, host=\"a\" | table _time host "
        "| fillcontinuous span=1s by host" % T0
    )
    text = _error_text(splunk, spl)
    assert "time buckets" in text, text
    assert "maxbuckets" not in text, text


def test_bucket_limit_error_below_the_default_suggests_raising_maxbuckets(splunk):
    # SPARSE at span=1m needs 121 buckets, over the lowered limit of 10.
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1m maxbuckets=10 by host")
    assert "time buckets" in text, text
    assert "raise maxbuckets" in text, text
    assert "100000" in text, text


# Unbinned rows 0.5 s apart, then one a day later: the most common gap is
# 0.5 s, which would need 172,800 buckets (item 322). A gap that is exact in
# binary, so the inferred span reads the same however splunkd rounds a time.
UNBINNED = (
    "| makeresults count=4 | streamstats count as n "
    "| eval _time=%d + if(n==4, 86400, n*0.5), host=\"a\" | table _time host" % T0
)


def test_an_inferred_span_over_the_bucket_limit_says_it_was_inferred_and_to_bin(splunk):
    text, rows = _refusal(splunk, UNBINNED + " | fillcontinuous by host")
    text = _command_message(text)
    assert text.startswith("fillcontinuous inferred span=500ms from the gaps between rows"), text
    # The times of the range are named: the first row and the one a day later.
    assert ("needs more than 100000 time buckets from %d.5 (2026-01-01 00:00:00 UTC) to %d "
            "(2026-01-02 00:00:00 UTC). Bin the rows first" % (T0, T0 + 86400)) in text, text
    # The advice comes last and splunkd cuts a command's error at 256 characters.
    assert text.rstrip().endswith(
        "Bin the rows first, for example bin _time span=1h, or give span=."), text
    assert "maxbuckets" not in text, text
    assert len(text) < 256, (len(text), text)
    assert rows == [], rows


def test_an_inferred_span_over_a_lowered_bucket_limit_still_offers_maxbuckets(splunk):
    text = _command_message(_error_text(splunk, UNBINNED + " | fillcontinuous maxbuckets=10 by host"))
    assert text.startswith("fillcontinuous inferred span=500ms"), text
    assert text.rstrip().endswith("give span=, or raise maxbuckets (up to 100000)."), text
    # Under the limit of 256 the dates do not fit beside this advice; the times stay.
    assert "more than 10 time buckets from %d.5 to %d. Bin the rows first" % (
        T0, T0 + 86400) in text, text
    assert len(text) < 256, (len(text), text)


def test_a_span_that_was_given_keeps_the_bucket_limit_wording(splunk):
    text = _command_message(_error_text(splunk, UNBINNED + " | fillcontinuous span=1ms by host"))
    assert text.startswith("Filling this range at span=0.001 would need more than"), text
    assert "inferred" not in text, text


def test_an_inferred_span_over_maxrows_says_it_was_inferred_and_to_bin(splunk):
    # Two unbinned times 0.5 s apart, each for two hosts: 2 buckets x 2 series, 4 rows.
    spl = (
        "| makeresults count=4 | streamstats count as n "
        "| eval _time=%d + if(n>2, 0.5, 0), host=if(n%%2==0, \"a\", \"b\") "
        "| table _time host | fillcontinuous maxrows=3 by host" % T0
    )
    text, rows = _refusal(splunk, spl)
    text = _command_message(text)
    assert text.startswith("fillcontinuous inferred span=500ms from the rows;"), text
    assert "2 bucket(s) across 2 series would produce 4 rows, over the 3 row limit." in text, text
    assert text.rstrip().endswith(
        "Bin the rows first, for example bin _time span=1h, give span=, "
        "or group by fewer fields."), text
    assert len(text) < 256, (len(text), text)
    assert rows == [], rows


def test_an_inferred_span_of_an_hour_or_more_over_maxrows_does_not_advise_binning(splunk):
    # SPARSE has one gap, 2 h: an inferred span of 2h, 2 buckets over 2 hosts, 4
    # rows. Binning at 1h would make that worse, so a wider span is the advice.
    text, rows = _refusal(splunk, SPARSE + " | fillcontinuous maxrows=3 by host")
    text = _command_message(text)
    assert text.startswith("fillcontinuous inferred span=2h from the rows;"), text
    assert "2 bucket(s) across 2 series would produce 4 rows, over the 3 row limit." in text, text
    assert text.rstrip().endswith(
        "Give a wider span=, narrow the time range, or group by fewer fields."), text
    assert "bin _time" not in text, text
    assert rows == [], rows


def test_an_inferred_span_of_an_hour_or_more_over_the_bucket_limit_does_not_advise_binning(splunk):
    # SPARSE's inferred 2h needs 2 buckets; maxbuckets=1 refuses them.
    text, rows = _refusal(splunk, SPARSE + " | fillcontinuous maxbuckets=1 by host")
    text = _command_message(text)
    assert text.startswith("fillcontinuous inferred span=2h from the gaps between rows"), text
    assert text.rstrip().endswith(
        "Give a wider span=, narrow the time range, or raise maxbuckets (up to 100000)."), text
    assert "bin _time" not in text, text
    assert rows == [], rows


# ---------------------------------------------------------------------------
# Multivalue group-by field
# ---------------------------------------------------------------------------

def _mv_key(row):
    """(epoch, host) with a multivalue host as a tuple; the JSON gives a list."""
    host = row["host"]
    if isinstance(host, list):
        host = tuple(host)
    return (int(float(row["epoch"])), host)


def test_a_multivalue_group_by_field_is_filled_as_one_series(search):
    """A host of ["a","b"] was a traceback (unhashable list); now it is one series."""
    rows = search(
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 7200, 0), host=if(n==1, split(\"a,b\", \",\"), \"a\"), count=n "
        "| table _time host count "
        "| fillcontinuous span=1h by host "
        "| eval epoch=_time | table epoch host count" % T0
    )
    keyed = {}
    for row in rows:
        key = _mv_key(row)
        assert key not in keyed, "duplicate row for %s" % (key,)
        keyed[key] = row

    ab = ("a", "b")
    assert set(keyed) == {(T0 + h * 3600, host) for h in range(3) for host in ("a", ab)}
    assert keyed[(T0, ab)]["count"] == "1"
    assert keyed[(T0 + 7200, "a")]["count"] == "2"
    for key in set(keyed) - {(T0, ab), (T0 + 7200, "a")}:
        assert keyed[key]["count"] == "0", key
    # Filled rows carry the same multivalue, not a joined string or a repr.
    assert keyed[(T0 + 3600, ab)]["host"] == ["a", "b"]
    assert keyed[(T0 + 7200, ab)]["host"] == ["a", "b"]


def test_a_multivalue_group_by_field_keeps_its_order_as_part_of_the_series(search):
    """["a","b"] and ["b","a"] are two series, as the README says."""
    rows = search(
        "| makeresults count=3 | streamstats count as n "
        "| eval _time=%d + if(n==3, 3600, 0), "
        "host=if(n==2, split(\"b,a\", \",\"), split(\"a,b\", \",\")), count=n "
        "| table _time host count "
        "| fillcontinuous span=1h by host "
        "| eval epoch=_time | table epoch host count" % T0
    )
    keyed = {_mv_key(row): row for row in rows}
    assert len(rows) == 4
    assert keyed[(T0, ("a", "b"))]["count"] == "1"
    assert keyed[(T0, ("b", "a"))]["count"] == "2"
    assert keyed[(T0 + 3600, ("a", "b"))]["count"] == "3"
    assert keyed[(T0 + 3600, ("b", "a"))]["count"] == "0"


def test_mvsort_before_the_command_makes_both_orders_one_series(search):
    """The README's advice for order-insensitive grouping does what it says."""
    rows = search(
        "| makeresults count=3 | streamstats count as n "
        "| eval _time=%d + if(n==3, 3600, 0), "
        "host=if(n==2, split(\"b,a\", \",\"), split(\"a,b\", \",\")), count=n "
        "| eval host=mvsort(host) "
        "| table _time host count "
        "| fillcontinuous span=1h by host "
        "| eval epoch=_time | table epoch host count" % T0
    )
    assert len(rows) == 3, rows
    assert all(row["host"] == ["a", "b"] for row in rows), rows
    assert sorted(row["count"] for row in rows) == ["1", "2", "3"]


# ---------------------------------------------------------------------------
# Order within a bucket (item 413)
# ---------------------------------------------------------------------------

# `stats ... by _time h` sorts the by values as text, byte by byte (observed on the dev
# Splunk: "9","10","2" come out 10, 2, 9). The command keeps that order in every bucket, so
# these tests compare it with stats on the same input instead of restating a list, and the
# first one also pins the literal order the README names. Empty and space-padded values are
# further down, with the rest of what must come back as it went in.

def _order_input(count, evals):
    """Every value at T0, and the last row again at T0+2h: the bucket in between is all filled
    rows and the last holds one real row among filled ones."""
    return (
        "| makeresults count=%d | streamstats count as n "
        "| eval _time=%d + if(n==%d, 7200, 0), %s" % (count, T0, count, evals)
    )


def _by_bucket(rows, fields):
    by_bucket = {}
    for row in rows:
        by_bucket.setdefault(int(float(row["epoch"])), []).append(tuple(row[f] for f in fields))
    return by_bucket


def _orders(search, count, evals, fields):
    """(order stats gave at T0, {epoch: order the command gave}) as lists of value tuples."""
    base = _order_input(count, evals) + " | stats count by _time %s" % " ".join(fields)
    show = " | eval epoch=_time | table epoch %s count" % " ".join(fields)
    stats_order = _by_bucket(search(base + show), fields)[T0]
    rows = search(base + " | fillcontinuous span=1h by %s" % " ".join(fields) + show)
    return stats_order, _by_bucket(rows, fields)


@pytest.mark.parametrize("values", [
    'h=case(n==1,"9",n==2,"10",n==3,"2",n==4,"9")',
    "h=case(n==1,9,n==2,10,n==3,2,n==4,9)",
], ids=["strings", "numbers"])
def test_numeric_group_values_keep_the_stats_order_in_every_bucket(search, values):
    stats_order, by_bucket = _orders(search, 4, values, ["h"])
    assert stats_order == [("10",), ("2",), ("9",)]
    assert sorted(by_bucket) == [T0, T0 + 3600, T0 + 7200]
    for epoch, order in by_bucket.items():
        assert order == stats_order, epoch


def test_mixed_group_values_keep_the_stats_order_in_every_bucket(search):
    values = ('h=case(n==1,"-1",n==2,"10",n==3,"9",n==4,"Z",n==5,"_x",n==6,"a",n==7,"z",'
              'n==8,"\u00e9",n==9,"a")')
    stats_order, by_bucket = _orders(search, 9, values, ["h"])
    assert len(stats_order) == 8
    assert sorted(by_bucket) == [T0, T0 + 3600, T0 + 7200]
    for epoch, order in by_bucket.items():
        assert order == stats_order, epoch


def test_two_group_by_fields_keep_the_stats_order_in_every_bucket(search):
    values = ('a=case(n==1,"1",n==2,"10",n==3,"1",n==4,"z",n==5,"z"), '
              'b=case(n==1,"z",n==2,"a",n==3,"10",n==4,"x",n==5,"x")')
    stats_order, by_bucket = _orders(search, 5, values, ["a", "b"])
    assert stats_order == [("1", "10"), ("1", "z"), ("10", "a"), ("z", "x")]
    assert sorted(by_bucket) == [T0, T0 + 3600, T0 + 7200]
    for epoch, order in by_bucket.items():
        assert order == stats_order, epoch


def test_sort_num_after_the_command_gives_numeric_order(search):
    """The README's advice for numeric order."""
    rows = search(
        _order_input(4, 'h=case(n==1,"9",n==2,"10",n==3,"2",n==4,"9")')
        + " | stats count by _time h | fillcontinuous span=1h by h "
        "| sort 0 _time num(h) | eval epoch=_time | table epoch h count"
    )
    by_bucket = _by_bucket(rows, ["h"])
    assert sorted(by_bucket) == [T0, T0 + 3600, T0 + 7200]
    for epoch, order in by_bucket.items():
        assert order == [("2",), ("9",), ("10",)], epoch


# ---------------------------------------------------------------------------
# Non-finite start and end
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("option", ["start=-inf", "start=nan", "end=1e400"])
def test_non_finite_start_or_end_is_a_readable_error(splunk, option):
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h %s by host" % option)
    assert "finite" in text, text
    assert option.split("=")[0] + "=" in text, text
    assert "OverflowError" not in text, text


def test_an_unreachable_finite_start_is_the_bucket_limit_error(splunk):
    # Finite, but (first - start) / span overflows, which used to escape as a
    # Python traceback.
    text = _error_text(
        splunk, SPARSE + " | fillcontinuous span=1ms start=-1.7e308 by host"
    )
    assert "time buckets" in text, text
    assert "OverflowError" not in text, text


# A day added to 1e300 is lost to rounding, so in a UTC search (no clock changes,
# whole days stepped on the local clock) these never reached the bucket limit, or
# ended in an OverflowError (item 381).
# The refusal names the time that stretches the range (item 402): the row's, or
# the option's when it set the edge, with no date for one outside years 1 to 9999.
@pytest.mark.parametrize("times,options,named", [
    pytest.param(("-1e300", "0"), "", "-1e300 to 0 (1970-01-01 00:00:00 UTC)", id="row-far-below"),
    pytest.param(("1.7e308",), "end=1.75e308", "1.7e308 to end=1.75e308", id="end-far-past"),
    pytest.param(("-1.7e308", "1.7e308"), "", "-1.7e308 to 1.7e308", id="rows-inf-apart"),
    pytest.param(("0", "10"), "start=-1e12", "start=-1e12 to 10 (1970-01-01 00:00:10 UTC)",
                 id="start-far-before"),
])
def test_an_absurd_time_is_the_bucket_limit_error(splunk, times, options, named):
    pick = ", ".join("n=%d, %s" % (n, value) for n, value in enumerate(times, 1))
    spl = (
        '| makeresults count=%d | streamstats count as n | eval _time=case(%s), host="a" '
        "| table _time host | fillcontinuous span=1d %s by host" % (len(times), pick, options)
    )
    text, rows = _refusal(splunk, spl, tz="UTC")
    text = _command_message(text)
    assert text.rstrip() == (
        "Filling this range at span=86400 would need more than 100000 time "
        "buckets from %s. Widen the span or narrow the time range." % named), text
    assert not rows, rows


# ---------------------------------------------------------------------------
# start= and end= give timechart's buckets for the same window (item 268)
# ---------------------------------------------------------------------------

ONE_ROW = "| makeresults | eval _time=%d, host=\"web01\", count=1 " % (T0 + 7200)
WINDOWS = [
    pytest.param(T0, T0 + 86400, id="aligned"),
    pytest.param(T0 + 1400, T0 + 86400, id="unaligned-start"),
    pytest.param(T0 + 1400, T0 + 84400, id="unaligned-both"),
]


@pytest.mark.parametrize("start,end", WINDOWS)
def test_start_and_end_give_the_same_buckets_as_timechart(splunk, start, end):
    timechart = splunk.oneshot(
        ONE_ROW + "| timechart span=1h count | eval epoch=_time | table epoch",
        earliest=str(start), latest=str(end))
    filled = splunk.oneshot(
        ONE_ROW + "| stats count by _time host "
        "| fillcontinuous span=1h start=%d end=%d by host "
        "| eval epoch=_time | table epoch" % (start, end),
        earliest="0", latest="+10y")
    expected = [T0 + 3600 * i for i in range(24)]
    assert _epochs(timechart) == expected, timechart
    assert _epochs(filled) == expected, filled


def test_start_and_end_give_the_same_local_days_as_timechart(splunk, sandbox):
    """Start 00:00:01 on 28 Mar keeps that day; end 31 Mar 00:00 is not a bucket."""
    start, end = LONDON_MIDNIGHT[("mar", 28)] + 1, LONDON_MIDNIGHT[("mar", 31)]
    london = _london(splunk, sandbox)
    row = "| makeresults | eval _time=%d, host=\"web01\", count=1 " % (
        LONDON_MIDNIGHT[("mar", 30)] + 12 * 3600)
    timechart = london.oneshot(
        row + "| timechart span=1d count | eval epoch=_time | table epoch",
        earliest=str(start), latest=str(end))
    filled = london.oneshot(
        row + "| bin _time span=1d | stats count by _time host "
        "| fillcontinuous span=1d start=%d end=%d by host "
        "| eval epoch=_time | table epoch" % (start, end),
        earliest="0", latest="+10y")
    expected = [LONDON_MIDNIGHT[("mar", d)] for d in (28, 29, 30)]
    assert _epochs(timechart) == expected, timechart
    assert _epochs(filled) == expected, filled


def test_start_and_end_give_timechart_buckets_at_a_millisecond_span(splunk):
    """1ms buckets at today's epochs: no bucket at end=, none a span before start=.

    Observed: timechart span=1ms over .119 to .127 gives the 8 buckets .119 to .126.
    Before the review's fix, float noise made fillcontinuous add the one at .127.
    """
    start, end = "1767225600.119", "1767225600.127"
    row = "| makeresults | eval _time=1767225600.123, host=\"web01\", count=1 "
    timechart = splunk.oneshot(
        row + "| timechart span=1ms count | eval epoch=_time | table epoch",
        earliest=start, latest=end)
    filled = splunk.oneshot(
        row + "| stats count by _time host "
        "| fillcontinuous span=1ms start=%s end=%s by host "
        "| eval epoch=_time | table epoch" % (start, end),
        earliest="0", latest="+10y")
    expected = [round(1767225600.119 + 0.001 * i, 3) for i in range(8)]
    assert [round(float(r["epoch"]), 3) for r in timechart] == expected, timechart
    assert [round(float(r["epoch"]), 3) for r in filled] == expected, filled


# ---------------------------------------------------------------------------
# A refused option says what it accepts (item 269)
# ---------------------------------------------------------------------------

# The recipe the start= message gives for a relative time. The unit suite pins
# the same text in the message; the test below runs it, so the advice works.
RELATIVE_START = '[| makeresults | eval start=relative_time(now(), "-3h@h") | return start]'


def _refused(splunk, options, *, by="host"):
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h %s by %s" % (options, by))
    for banned in ("Illegal value", "Traceback", "exited unexpectedly"):
        assert banned not in text, text
    return text


@pytest.mark.parametrize("options,option,expected", [
    ("maxbuckets=200000", "maxbuckets=", ["from 1 to 100000", "lower", "not raise"]),
    ("maxbuckets=abc", "maxbuckets=", ["from 1 to 100000"]),
    ("maxbuckets=0", "maxbuckets=", ["from 1 to 100000"]),
    ('maxbuckets=""', "maxbuckets=", ["is empty", "leave maxbuckets= out"]),
    ("maxbuckets=" + "9" * 5000, "maxbuckets=", ["from 1 to 100000", "..."]),
    ("maxrows=0", "maxrows=", ["from 1 to 1000000"]),
    ("maxrows=1000001", "maxrows=", ["from 1 to 1000000", "not raise"]),
    ('marker="a b"', "marker=", ["letters, digits", "marker=was_filled"]),
    ('marker="{x}"', "marker=", ["{x}", "letters, digits"]),
    ('marker=""', "marker=", ["is empty"]),
    ("start=-24h@h", "start=", ["epoch seconds", "start=1767225600", "-24h@h", "relative_time",
                                "start=earliest"]),
    ("end=now", "end=", ["epoch seconds", "end=1767225600", "end=latest"]),
    ("start=latest", "start=", ["epoch seconds", "start=earliest", "relative_time"]),
    ("end=earliest", "end=", ["epoch seconds", "end=latest", "relative_time"]),
    ('start=""', "start=", ["is empty", "epoch seconds"]),
    ("start=1767227000 end=1767200000", "end=", ["later than", "swap"]),
    ("start=1767225600 end=1767225600", "end=", ["later than", "no time"]),
])
def test_a_refused_option_says_what_it_accepts(splunk, options, option, expected):
    text = _refused(splunk, options)
    assert option in text, text
    for part in expected:
        assert part in text, text
    assert len(text) < 1500, "a huge value must not be echoed in full"


@pytest.mark.parametrize("by", ['"a b"', '"host, {y}"'])
def test_a_by_field_name_that_cannot_be_used_says_how_to_list_it(splunk, by):
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h by=%s" % by)
    assert "by=" in text and "letters, digits" in text, text
    assert 'by "Cost Center"' in text, text
    for banned in ("Illegal value", "Traceback", "exited unexpectedly"):
        assert banned not in text, text


def test_a_fill_past_maxrows_is_refused_whole_with_both_factors_and_no_rows(splunk):
    # SPARSE at 1h is 3 buckets over 2 hosts: 6 rows, over a limit of 4.
    text, rows = _refusal(splunk, SPARSE + " | fillcontinuous span=1h maxrows=4 by host")
    assert "would produce 6 rows" in text, text
    assert "3 bucket(s) across 2 series" in text, text
    assert "over the 4 row limit" in text, text
    # The advice comes last and splunkd cuts a command's error at 256 characters.
    assert text.rstrip().endswith("group by fewer or lower-cardinality fields."), text
    assert "Widen the span" in text and "narrow the time range" in text, text
    assert len(text) < 256, (len(text), text)
    assert rows == [], rows
    for banned in ("Traceback", "exited unexpectedly"):
        assert banned not in text, text


def test_a_fill_exactly_at_maxrows_still_runs(search):
    rows = search(SPARSE + " | fillcontinuous span=1h maxrows=6 by host")
    assert len(rows) == 6, rows


ONE_BUCKET_NOTE = (
    "fillcontinuous added no rows: all rows with a numeric _time are in one time bucket, "
    "so no span could be worked out. To add buckets before or after it, give span= with "
    "start= or end=")


def test_a_single_time_bucket_without_a_span_comes_back_with_a_message(splunk):
    # SPARSE's first two rows are web01 and web02, both at T0.
    body = _run(splunk, SPARSE + " | head 2 | fillcontinuous marker=was_filled by host"
                " | eval epoch=_time | table epoch host count was_filled",
                earliest="-24h", latest="now")
    rows = body.get("results", [])
    assert [(int(float(r["epoch"])), r["host"], r["count"], r["was_filled"]) for r in rows] \
        == [(T0, "web01", "10", "0"), (T0, "web02", "20", "0")], body
    said = [(m.get("type"), m.get("text", "")) for m in body.get("messages", [])]
    assert [kind for kind, text in said if ONE_BUCKET_NOTE + "." in text] == ["INFO"], said
    assert "row(s) across" not in _texts(body), said
    assert not [kind for kind, _ in said if kind in ("ERROR", "FATAL")], said


@pytest.mark.parametrize("option", ["start=%d" % (T0 - 600), "end=%d" % (T0 + 600)])
def test_a_single_time_bucket_with_a_bound_and_no_span_is_refused_and_returns_no_rows(
        splunk, option):
    text, rows = _refusal(splunk, SPARSE + " | head 1 | fillcontinuous %s by host" % option)
    assert "Cannot infer a span from a single time bucket" in text, text
    assert "fillcontinuous span=1h by host" in text, text
    assert len(text) < 256, (len(text), text)
    assert rows == [], rows


@pytest.mark.parametrize("option,offsets", [
    ("start=%d" % (T0 - 600), [-600, -300, 0]),
    ("end=%d" % (T0 + 600), [0, 300]),
])
def test_the_one_bucket_messages_advice_adds_buckets(search, option, offsets):
    rows = search(SPARSE + " | head 1 | fillcontinuous span=5m %s by host"
                  " | eval epoch=_time | table epoch host count" % option)
    assert _epochs(rows) == [T0 + offset for offset in offsets], rows


def test_an_all_time_search_of_one_bucket_keeps_its_row_and_asks_for_epoch_seconds(splunk):
    body = _run(splunk, SPARSE + " | head 1 | fillcontinuous start=earliest end=latest by host"
                " | eval epoch=_time | table epoch host count")
    assert _epochs(body.get("results", [])) == [T0], body
    texts = _texts(body)
    assert "start=earliest: the search has no earliest time, so filling" in texts, body
    assert ONE_BUCKET_NOTE + " in epoch seconds." in texts, body


def test_a_single_time_bucket_with_a_span_is_not_refused(search):
    rows = search(SPARSE + " | head 1 | fillcontinuous span=1h by host")
    assert len(rows) == 1, rows


def test_an_inverted_range_is_refused_and_returns_no_rows(splunk):
    text = _error_text(
        splunk, SPARSE + " | fillcontinuous span=1h start=%d end=%d by host" % (T0 + 9000, T0))
    assert "later than" in text, text


def test_the_relative_time_advice_in_the_message_works(search, splunk):
    # The message must carry the recipe this test runs, word for word.
    text = _refused(splunk, "start=-24h@h")
    assert "[| makeresults | eval start=relative_time(now(), \"-24h@h\") | return start]" in text, text

    rows = search(
        "| makeresults | eval _time=relative_time(now(), \"-1h@h\"), host=\"a\", count=1 "
        "| fillcontinuous span=1h %s by host | eval epoch=_time | table epoch host count"
        % RELATIVE_START)
    # -3h@h up to the row's hour is 3 buckets, 2 if the clock crossed an hour
    # between the two now() calls.
    assert len(rows) >= 2, rows
    assert any(row["count"] == "0" for row in rows), rows


def test_forms_the_sdk_validators_took_are_still_taken(search):
    rows = search(
        SPARSE + ' | fillcontinuous span=1h maxbuckets=" 10 " maxrows=+100 marker=-x '
                 "by host | eval epoch=_time | table epoch host count")
    assert len(rows) == 6, rows


def test_a_span_too_large_to_represent_is_refused(splunk):
    # float() turned 400 digits into inf, which put every row in one bucket and
    # dropped start= and end= without a word (found in review of item 269).
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=%ss start=%d end=%d by host"
                       % ("9" * 400, T0, T0 + 9000))
    assert "too large" in text and "1h" in text, text
    for banned in ("Illegal value", "Traceback", "exited unexpectedly"):
        assert banned not in text, text


# ---------------------------------------------------------------------------
# An option the command does not take (item 273)
# ---------------------------------------------------------------------------

LISTED = "span, fillvalue, marker, start, end, maxbuckets, maxrows, by"


@pytest.mark.parametrize("option,expected", [
    ("maxbucket=10", ["Unrecognized option: maxbucket=10", "did you mean maxbuckets?"]),
    ("Span=1h", ["did you mean span?"]),
    ("zzzzzz=1", ["Unrecognized option: zzzzzz=1"]),
    ("max{x}=10", ["Unrecognized option: max{x}=10"]),
    ("bogus={0}", ["Unrecognized option: bogus={0}"]),
    ('bogus="}{"', ["bogus=}{"]),
    ("record=a{b", ["Illegal value: record=a{b (use false, or leave it out: recording is not "
                    "supported)."]),
    ("record=true", ["Illegal value: record=true (use false, or leave it out: recording is not "
                     "supported)."]),
    ("logging_configuration=/etc/passwd",
     ["Illegal value: logging_configuration=/etc/passwd (use a file name in the app's "
      "local or default folder)."]),
    ("logging_configuration=../../../../../../../../etc/passwd",
     ["Illegal value: logging_configuration=", "local or default folder)."]),
])
def test_a_wrong_option_says_what_the_command_takes(splunk, option, expected):
    # Before item 273 the first said only "Unrecognized option: maxbucket=10"
    # and the others ended in "External search command exited unexpectedly".
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h %s by host" % option)
    for banned in ("Traceback", "exited unexpectedly", "root:"):
        assert banned not in text, text
    for part in expected:
        assert part in text, text
    if "Illegal" not in text:
        assert LISTED in text, text


def test_the_fillgaps_alias_refuses_to_record(splunk):
    text = _error_text(splunk, SPARSE + " | fillgaps span=1h record=t by host")
    assert "Illegal value: record=t (use false, or leave it out" in text, text


def test_a_false_record_changes_nothing(search):
    spl = SPARSE + " | fillcontinuous span=1h %s by host | eval epoch=_time | table epoch host count"
    rows = search(spl % "record=false")
    assert len(rows) == 6, rows
    assert _grid(rows) == _grid(search(spl % ""))


def test_two_unknown_options_are_reported_in_one_message(splunk):
    text = _error_text(
        splunk, SPARSE + " | fillcontinuous span=1h maxbucket=10 maxrow=5 by host")
    assert "Unrecognized options: maxbucket=10 (did you mean maxbuckets?), maxrow=5" in text, text


# ---------------------------------------------------------------------------
# start=earliest and end=latest read the search's own time range (item 270)
# ---------------------------------------------------------------------------

def _run(splunk, spl, earliest=None, latest=None, tz=None):
    """The whole oneshot response: ``results`` and the ``messages`` a user sees."""
    params = {"search": spl, "exec_mode": "oneshot", "count": 0}
    if earliest is not None:
        params["earliest_time"] = earliest
    if latest is not None:
        params["latest_time"] = latest
    if tz is not None:
        params["tz"] = tz
    return splunk.request("POST", "/services/search/jobs", params)


@pytest.mark.parametrize("start,end", WINDOWS)
def test_start_earliest_and_end_latest_give_the_same_buckets_as_timechart(splunk, start, end):
    """The time picker's window, with no epoch typed, is timechart's window."""
    timechart = splunk.oneshot(
        ONE_ROW + "| timechart span=1h count | eval epoch=_time | table epoch",
        earliest=str(start), latest=str(end))
    filled = splunk.oneshot(
        ONE_ROW + "| stats count by _time host "
        "| fillcontinuous span=1h start=earliest end=latest by host "
        "| eval epoch=_time | table epoch",
        earliest=str(start), latest=str(end))
    expected = [T0 + 3600 * i for i in range(24)]
    assert _epochs(timechart) == expected, timechart
    assert _epochs(filled) == expected, filled


def test_the_keywords_take_the_searchs_own_earliest_and_latest_modifiers(splunk):
    """earliest=-3h@h latest=-1h@h in the search string beats the time picker.

    addinfo, after the command, reports the window the search ran over, so the
    expected buckets come from the same search and no clock is compared.

    The search runs with tz=UTC so the admin's own zone does not decide it
    (#414). On the dev Splunk, -3h@h and ``bin _time span=1h`` both gave whole
    UTC hours in Asia/Kolkata and Australia/Adelaide too, while @d followed the
    zone; the pin keeps the test from relying on that.
    """
    rows = splunk.oneshot(
        "search index=_internal earliest=-3h@h latest=-1h@h | head 1 "
        "| eval host=\"a\" | bin _time span=1h | stats count by _time host "
        "| fillcontinuous span=1h start=earliest end=latest by host "
        "| addinfo | eval epoch=_time, lo=info_min_time, hi=info_max_time "
        "| table epoch lo hi",
        earliest="-24h", latest="now", tz="UTC")
    lo, hi = int(float(rows[0]["lo"])), int(float(rows[0]["hi"]))
    assert hi - lo == 7200 and lo % 3600 == 0, rows
    assert _epochs(rows) == [lo, lo + 3600], rows


@pytest.mark.parametrize("options", [
    "start=earliest end=%d" % (T0 + 86400),
    "start=%d end=latest" % T0,
    'start=" Earliest " end=LATEST',
])
def test_a_keyword_mixes_with_epoch_seconds_and_ignores_case(splunk, options):
    rows = splunk.oneshot(
        ONE_ROW + "| stats count by _time host "
        "| fillcontinuous span=1h %s by host | eval epoch=_time | table epoch" % options,
        earliest=str(T0), latest=str(T0 + 86400))
    assert _epochs(rows) == [T0 + 3600 * i for i in range(24)], rows


def test_the_keywords_give_the_same_local_days_as_timechart(splunk, sandbox):
    start, end = LONDON_MIDNIGHT[("mar", 28)] + 1, LONDON_MIDNIGHT[("mar", 31)]
    london = _london(splunk, sandbox)
    row = "| makeresults | eval _time=%d, host=\"web01\", count=1 " % (
        LONDON_MIDNIGHT[("mar", 30)] + 12 * 3600)
    timechart = london.oneshot(
        row + "| timechart span=1d count | eval epoch=_time | table epoch",
        earliest=str(start), latest=str(end))
    filled = london.oneshot(
        row + "| bin _time span=1d | stats count by _time host "
        "| fillcontinuous span=1d start=earliest end=latest by host "
        "| eval epoch=_time | table epoch",
        earliest=str(start), latest=str(end))
    expected = [LONDON_MIDNIGHT[("mar", d)] for d in (28, 29, 30)]
    assert _epochs(timechart) == expected, timechart
    assert _epochs(filled) == expected, filled


def test_the_keywords_keep_milliseconds_at_a_millisecond_span(splunk):
    start, end = "1767225600.119", "1767225600.127"
    row = "| makeresults | eval _time=1767225600.123, host=\"web01\", count=1 "
    filled = splunk.oneshot(
        row + "| stats count by _time host "
        "| fillcontinuous span=1ms start=earliest end=latest by host "
        "| eval epoch=_time | table epoch",
        earliest=start, latest=end)
    expected = [round(1767225600.119 + 0.001 * i, 3) for i in range(8)]
    assert [round(float(r["epoch"]), 3) for r in filled] == expected, filled


def test_an_all_time_search_fills_only_between_the_datas_own_buckets(splunk):
    """No earliest and no latest: nothing to fill outside the data, and it says so."""
    body = _run(splunk, SPARSE + " | fillcontinuous span=1h start=earliest end=latest by host"
                " | eval epoch=_time | table epoch host count")
    rows = body.get("results", [])
    assert len(rows) == 6, body
    assert sorted(set(_epochs(rows))) == [T0, T0 + 3600, T0 + 7200], rows
    texts = " ".join(m.get("text", "") for m in body.get("messages", []))
    assert START_NOTE in texts, body
    assert END_NOTE in texts, body


# tstats and mstats take their times in the where clause. With only earliest=
# there, Splunk reports the latest time as 2147483647 (19 January 2038).
_WHERE_TIME_SEARCHES = {
    "tstats": "| tstats count where index=_internal earliest=-15m@m %s by _time span=1m ",
    "mstats": "| mstats count(_value) as count where index=_metrics metric_name=* "
              "earliest=-15m@m %s span=1m ",
}


@pytest.mark.parametrize("command_name", sorted(_WHERE_TIME_SEARCHES))
def test_end_latest_ends_at_the_data_when_the_where_clause_has_no_latest(splunk, command_name):
    """It filled every bucket up to 2038, or stopped on the bucket limit."""
    # The five oldest minutes, without the third: rows still arriving do not matter.
    body = _run(splunk, _WHERE_TIME_SEARCHES[command_name] % ""
                + "| sort 0 _time | head 5 | streamstats count as n | where n!=3 "
                "| eval host=\"a\" | table _time host count "
                "| fillcontinuous span=1m marker=f start=earliest end=latest by host "
                "| addinfo | eval epoch=_time, hi=info_max_time | table epoch host count f hi")
    rows = body.get("results", [])
    said = [m.get("text", "") for m in body.get("messages", [])]
    assert rows, body
    # The premise: should Splunk report no latest time another way, say so.
    assert float(rows[0]["hi"]) == 2147483647, rows
    first = _epochs(rows)[0]
    assert _epochs(rows) == [first + 60 * i for i in range(5)], body
    assert [r["f"] for r in rows] == ["0", "0", "1", "0", "0"], rows
    assert END_NOTE in said, said
    assert START_NOTE not in said, said


@pytest.mark.parametrize("command_name", sorted(_WHERE_TIME_SEARCHES))
def test_end_latest_uses_a_latest_time_given_in_the_where_clause(splunk, command_name):
    """What the message advises: give the search a latest time."""
    body = _run(splunk, _WHERE_TIME_SEARCHES[command_name] % "latest=@m"
                + "| sort 0 _time | head 5 | eval host=\"a\" "
                "| table _time host count "
                "| fillcontinuous span=1m start=earliest end=latest by host "
                "| addinfo | eval epoch=_time, hi=info_max_time | table epoch host count hi")
    rows = body.get("results", [])
    said = [m.get("text", "") for m in body.get("messages", [])]
    assert rows, body
    assert _epochs(rows)[-1] == int(float(rows[0]["hi"])) - 60, body
    assert START_NOTE not in said and END_NOTE not in said, said


def test_a_search_with_an_earliest_and_no_latest_falls_back_on_end_only(splunk):
    body = _run(splunk, SPARSE + " | fillcontinuous span=1h start=earliest end=latest by host"
                " | eval epoch=_time | table epoch host count", earliest=str(T0 - 7200))
    rows = body.get("results", [])
    assert sorted(set(_epochs(rows))) == [T0 - 7200 + 3600 * i for i in range(5)], rows
    texts = " ".join(m.get("text", "") for m in body.get("messages", []))
    assert "end=latest: the search has no latest time" in texts, body
    assert "start=earliest: the search has no earliest" not in texts, body


def test_the_window_still_meets_the_bucket_limit(splunk):
    body = _run(splunk, SPARSE + " | fillcontinuous span=1s start=earliest end=latest by host",
                earliest="-7d", latest="now")
    texts = " ".join(m.get("text", "") for m in body.get("messages", []))
    assert "more than 100000 time buckets" in texts and not body.get("results"), body


def test_an_end_before_the_searchs_earliest_is_refused(splunk):
    body = _run(splunk, SPARSE + " | fillcontinuous span=1h start=earliest end=%d by host" % T0,
                earliest=str(T0 + 7200), latest=str(T0 + 86400))
    texts = " ".join(m.get("text", "") for m in body.get("messages", []))
    assert "later than" in texts and not body.get("results"), body
    assert "end=%d is not later than start=earliest" % T0 in texts, body
    assert "(%d)" % (T0 + 7200) in texts and "swap" not in texts, body


# ---------------------------------------------------------------------------
# A group-by field that is on no row
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("typed,suggestion", [("hots", "host"), ("Host", "host")])
def test_a_group_by_field_on_no_row_is_refused_and_the_real_one_suggested(
        splunk, typed, suggestion):
    """Without it every series merged and the real host column was filled with 0."""
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h by %s" % typed)
    assert "cannot group by %s (did you mean %s?)" % (typed, suggestion) in text, text
    assert "no row with a _time has that field" in text, text
    for banned in ("Traceback", "exited unexpectedly"):
        assert banned not in text, text


def test_every_group_by_field_on_no_row_is_named_in_one_message(splunk):
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h by hots, zzzzzz")
    assert "cannot group by hots (did you mean host?), zzzzzz:" in text, text
    assert "no row with a _time has these fields" in text, text


def test_a_group_by_field_with_no_close_name_lists_the_fields_the_rows_have(splunk):
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h by zzzzzz")
    assert "cannot group by zzzzzz:" in text, text
    assert text.rstrip().endswith("The rows have: host, count."), text


def test_the_group_by_refusal_is_whole_in_what_splunkd_shows(splunk):
    # splunkd cuts a command's error at 256 characters; the advice comes last.
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h by %s" % ("h" * 200))
    assert "cannot group by" in text and "..." in text, text
    assert text.rstrip().endswith("The rows have: host, count."), text


def test_a_group_by_field_on_only_some_rows_still_fills(search):
    rows = search(
        SPARSE + " | eval region=if(host==\"web01\", \"eu\", null()) "
        "| fillcontinuous span=1h by host, region | eval epoch=_time | table epoch host region")
    # Two series (web01 in eu, web02 with no region) over three buckets.
    assert len(rows) == 6, rows
    assert all(r.get("region") == "eu" for r in rows if r["host"] == "web01"), rows
    assert not any(r.get("region") for r in rows if r["host"] == "web02"), rows


# ---------------------------------------------------------------------------
# A quoted group-by field name that contains a comma stays one field (#300)
# ---------------------------------------------------------------------------

def _two_rows_on(field):
    """x at T0 and y at T0+2h, on a field whose name holds a comma."""
    return (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 7200, 0), \"%s\"=if(n==1, \"x\", \"y\"), count=1 "
        "| fields - n" % (T0, field))


def _series_grid(rows, field):
    grid = {}
    for row in rows:
        key = (int(float(row["epoch"])), row[field])
        assert key not in grid, "duplicate row for %s" % (key,)
        grid[key] = row["count"]
    return grid


@pytest.mark.parametrize("field", ["Region, Zone", "Region,Zone"])
def test_a_quoted_group_by_name_with_a_comma_is_one_field(search, field):
    """Without it the name was split in two and the search was refused (1.1.17)."""
    rows = search(
        _two_rows_on(field) + " | fillcontinuous span=1h by \"%s\" "
        "| eval epoch=_time | table epoch \"%s\" count" % (field, field))
    expected = {(T0 + h * 3600, v): "0" for h in range(3) for v in ("x", "y")}
    expected[(T0, "x")] = "1"
    expected[(T0 + 7200, "y")] = "1"
    assert len(rows) == 6, rows
    assert _series_grid(rows, field) == expected, rows


def test_a_quoted_name_with_a_comma_may_be_listed_with_other_fields(search):
    spl = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 7200, 0), \"Region, Zone\"=\"x\", "
        "host=if(n==1, \"a\", \"b\"), count=1 | fields - n" % T0)
    for by in ('"Region, Zone", host', 'host, "Region, Zone"', 'host "Region, Zone"'):
        rows = search(
            spl + " | fillcontinuous span=1h by %s | eval epoch=_time "
            "| table epoch \"Region, Zone\" host count" % by)
        assert len(rows) == 6, (by, rows)
        assert {(int(float(r["epoch"])), r["host"]) for r in rows} == {
            (T0 + h * 3600, v) for h in range(3) for v in ("a", "b")}, (by, rows)
        assert all(r["Region, Zone"] == "x" for r in rows), (by, rows)


def test_a_misspelt_quoted_name_is_refused_with_the_name_quoted_as_it_is_typed(splunk):
    text = _error_text(
        splunk, _two_rows_on("Region, Zone") + ' | fillcontinuous span=1h by "Region, Zon"')
    assert 'cannot group by "Region, Zon" (did you mean "Region, Zone"?)' in text, text
    for banned in ("Traceback", "exited unexpectedly"):
        assert banned not in text, text


@pytest.mark.parametrize("field,typed", [
    ("Region, Zone", "'Region, Zone'"),
    ("Cost Center", "'Cost Center'"),
    # The middle word is a piece of the name too, not a misspelling of count.
    ("Server Count Total", "'Server Count Total'"),
])
def test_a_single_quoted_group_by_name_is_refused_with_the_double_quote_advice(
        splunk, field, typed):
    """Splunk keeps single quotes on, so the name was split and the advice was a misspelling's."""
    text = _error_text(
        splunk, _two_rows_on(field) + " | fillcontinuous span=1h by %s" % typed)
    assert "cannot group by" in text, text
    assert 'Use double quotes: by "%s"' % field in text, text
    assert "Check the spelling" not in text and "did you mean" not in text, text
    for banned in ("Traceback", "exited unexpectedly"):
        assert banned not in text, text


# ---------------------------------------------------------------------------
# A quoted group-by name that holds an equals sign (#482)
# ---------------------------------------------------------------------------

def _rows_with_an_equals_field(second="x"):
    """Rows at T0 and T0+2h with the field a=b. eval refuses that name; rename takes it."""
    return (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 7200, 0), v=if(n==1, \"x\", \"%s\"), host=\"h\", count=1 "
        "| rename v as \"a=b\" | fields - n" % (T0, second))


@pytest.mark.parametrize("by", [
    'by "a=b"', 'by "a=b", host', 'by host, "a=b"', 'by "a=b" host', 'by host,"a=b"', '"a=b"',
    # An option quoted whole is still the option, also beside such a name.
    '"span=1h" by "a=b"',
])
def test_a_quoted_group_by_name_with_an_equals_sign_is_a_field(search, by):
    """Refused as an unknown option "a" until 1.1.41."""
    rows = search(
        _rows_with_an_equals_field() + " | fillcontinuous span=1h %s "
        "| eval epoch=_time | table epoch \"a=b\" host count" % by)
    assert [(int(float(r["epoch"])), r["a=b"], r["count"]) for r in rows] == [
        (T0, "x", "1"), (T0 + 3600, "x", "0"), (T0 + 7200, "x", "1")], rows
    # Not grouped by, host is a value column here, so the added row has fillvalue.
    assert [r.get("host", "") for r in rows] == ["h", "h" if "host" in by else "0", "h"], rows


def test_each_value_of_a_field_with_an_equals_sign_is_its_own_series(search):
    rows = search(
        _rows_with_an_equals_field("y") + " | fillcontinuous span=1h by \"a=b\" "
        "| eval epoch=_time | table epoch \"a=b\" count")
    assert _series_grid(rows, "a=b") == {
        (T0, "x"): "1", (T0, "y"): "0", (T0 + 3600, "x"): "0", (T0 + 3600, "y"): "0",
        (T0 + 7200, "x"): "0", (T0 + 7200, "y"): "1"}, rows


def test_a_quoted_fillvalue_with_an_equals_sign_is_still_the_value(search):
    rows = search(
        _rows_with_an_equals_field() + " | fillcontinuous span=1h fillvalue=\"x=y\" by \"a=b\" "
        "| eval epoch=_time | table epoch \"a=b\" count")
    assert [r["count"] for r in rows] == ["1", "x=y", "1"], rows


@pytest.mark.parametrize("command,said", [
    ('span=1h by "a=c"', 'cannot group by "a=c" (did you mean "a=b"?)'),
    ('span=1h "maxbucket=10" by "a=b"', "maxbucket=10 (did you mean maxbuckets?)"),
    ('span=1h maxbucket="10" by "a=b"', "maxbucket=10 (did you mean maxbuckets?)"),
    ("span=1h by a=b", "Unrecognized option: a=b."),
    ('span=1h by=end=x', "it reads as the end= option, quoted or not."),
    ('span=1h by "end=x"', '"end=x" was read as the end= option, quoted or not.'),
])
def test_an_equals_sign_that_names_no_field_is_refused_with_what_to_type(splunk, command, said):
    text = _error_text(splunk, _rows_with_an_equals_field() + " | fillcontinuous %s" % command)
    assert said in _command_message(text), text
    for banned in ("Traceback", "exited unexpectedly"):
        assert banned not in text, text


# Splunk leaves single quotes on the arguments and splits at the spaces and
# commas inside them; the comma is lost, so only a whole name can be shown (#484).
_QUOTE = " Single quotes do not group a name. Use double quotes: by %s."


@pytest.mark.parametrize("command,message", [
    ("by 'a=b'", "'a=b'." + _QUOTE % '"a=b"'),
    ("by host, 'a=b'", "'a=b'." + _QUOTE % '"a=b"'),
    ("'a=b'", "'a=b'." + _QUOTE % '"a=b"'),
    ("by 'a=b c'", "'a=b." + _QUOTE % '"Cost Center"'),
    ("by 'a=b, c=d'", "'a=b, c=d'." + _QUOTE % '"Cost Center"'),
    ("by 'end=x'", "'end=x' (did you mean end?). To group by a field of that name, "
     "rename it before this command: in double quotes too it is read as the end= option."),
    ("'maxbucket=10' by host",
     "'maxbucket=10' (did you mean maxbuckets?). fillcontinuous takes these options: "
     "span, fillvalue, marker, start, end, maxbuckets, maxrows, by."),
    ("by 'maxbucket=10'",
     "'maxbucket=10' (did you mean maxbuckets?)." + _QUOTE % '"maxbucket=10"'),
])
def test_a_single_quoted_name_with_an_equals_sign_is_told_to_use_double_quotes(
        splunk, command, message):
    text = _error_text(
        splunk, _rows_with_an_equals_field() + " | fillcontinuous span=1h %s" % command)
    head = "Unrecognized options: " if "c=d" in command else "Unrecognized option: "
    assert _command_message(text).rstrip() == head + message, text


def test_the_readmes_rename_for_a_name_like_an_option_runs_as_written(search):
    rows = search(
        _rows_with_an_equals_field() + " | rename \"a=b\" as \"end=x\" "
        "| rename \"end=x\" as endx | fillcontinuous span=1h by endx "
        "| rename endx as \"end=x\" | eval epoch=_time | table epoch \"end=x\" count")
    assert [(r["end=x"], r["count"]) for r in rows] == [("x", "1"), ("x", "0"), ("x", "1")], rows


def test_a_single_quoted_name_no_row_has_gets_the_general_example(splunk):
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h by 'Cost Center'")
    assert 'Use double quotes: by "Cost Center"' in text, text


def test_a_quote_inside_a_name_is_not_taken_for_a_quoting_slip(splunk):
    text = _error_text(splunk, SPARSE + " | fillcontinuous span=1h by O'Brien")
    assert "double quotes" not in text, text


def test_the_unquoted_comma_list_still_splits(search):
    rows = search(
        SPARSE + " | eval region=\"eu\" | fillcontinuous span=1h by host,region "
        "| eval epoch=_time | table epoch host region")
    assert len(rows) == 6, rows
    assert {r["region"] for r in rows} == {"eu"}, rows


# ---------------------------------------------------------------------------
# README promises that had no live test (#301): fillvalue, a bare quoted name
# with a space, the inferred span, rows without a numeric _time, and _time in
# the by list.
# ---------------------------------------------------------------------------

REAL_KEYS = {(T0, "web01"), (T0, "web02"), (T0 + 7200, "web01")}


def test_a_fillvalue_is_written_as_the_literal_text_on_synthesised_rows_only(search):
    rows = search(SPARSE + ' | fillcontinuous span=1h fillvalue="N/A" by host '
                           "| eval epoch=_time | table epoch host count")
    grid = _grid(rows)
    assert len(grid) == 6, rows
    real = {(T0, "web01"): "10", (T0, "web02"): "20", (T0 + 7200, "web01"): "30"}
    for key, row in grid.items():
        assert row["count"] == real.get(key, "N/A"), (key, row)


def test_the_word_null_as_a_fillvalue_is_text_not_a_null(search):
    rows = search(SPARSE + ' | fillcontinuous span=1h fillvalue="null" by host '
                           "| eval epoch=_time, was_null=if(isnull(count), 1, 0) "
                           "| table epoch host count was_null")
    filled = [r for key, r in _grid(rows).items() if key not in REAL_KEYS]
    assert len(filled) == 3, rows
    assert {r["count"] for r in filled} == {"null"}, filled
    assert {r["was_null"] for r in filled} == {"0"}, filled


def test_an_empty_fillvalue_leaves_the_field_genuinely_null(search):
    rows = search(SPARSE + ' | fillcontinuous span=1h fillvalue="" by host '
                           "| eval epoch=_time, was_null=if(isnull(count), 1, 0) "
                           "| table epoch host count was_null")
    grid = _grid(rows)
    assert len(grid) == 6, rows
    for key, row in grid.items():
        assert row["was_null"] == ("0" if key in REAL_KEYS else "1"), (key, row)


def _cost_centers(by):
    """a at T0 and T0+2h, b at T0+1h: a on a field whose name holds a space."""
    return (
        "| makeresults count=3 | streamstats count as n "
        "| eval _time=%d + 3600*case(n==1, 0, n==2, 2, true(), 1), "
        "\"Cost Center\"=if(n==3, \"b\", \"a\"), host=\"h\", count=n | fields - n "
        "| fillcontinuous span=1h by %s | eval epoch=_time "
        "| table epoch \"Cost Center\" count" % (T0, by))


@pytest.mark.parametrize("by", ['"Cost Center"', 'host, "Cost Center"'])
def test_a_quoted_group_by_name_with_a_space_is_filled_per_series(search, by):
    rows = search(_cost_centers(by))
    # Series a has rows at hours 0 and 2, b at hour 1: each gets the other hours.
    assert _series_grid(rows, "Cost Center") == {
        (T0, "a"): "1", (T0 + 3600, "a"): "0", (T0 + 7200, "a"): "2",
        (T0, "b"): "0", (T0 + 3600, "b"): "3", (T0 + 7200, "b"): "0",
    }, rows


def _hours_left_out(hours):
    """One row of host a at each of ``hours`` after T0, filled with no span."""
    cases = ", ".join("n==%d, %d" % (i + 1, hour) for i, hour in enumerate(hours))
    return (
        "| makeresults count=%d | streamstats count as n "
        "| eval _time=%d + 3600*case(%s), host=\"a\", count=n | fields - n "
        "| fillcontinuous marker=was_filled by host "
        "| eval epoch=_time | table epoch host count was_filled"
        % (len(hours), T0, cases))


def test_the_span_left_out_is_the_smallest_gap_that_divides_the_others(search):
    """Rows at hours 0, 2, 4, 8 and 9: gaps of 2, 2, 4 and 1 hours (item 450).

    Every gap is a whole multiple of the 1h one, so hours 1, 3, 5, 6 and 7 are
    filled, although most rows are two hours apart.
    """
    rows = search(_hours_left_out((0, 2, 4, 8, 9)))
    assert [int(float(r["epoch"])) for r in rows] == [
        T0 + h * 3600 for h in range(10)], rows
    assert [r["was_filled"] for r in rows] == [
        "0", "1", "0", "1", "0", "1", "1", "1", "0", "0"], rows


def test_gaps_with_no_smallest_divisor_are_filled_at_the_most_common_one(splunk):
    """Hours 0, 2, 4 and 7: 3h is no multiple of 2h, so 2h fills only hour 6."""
    body = _run(splunk, _hours_left_out((0, 2, 4, 7)))
    rows = body.get("results", [])
    assert [(int(float(r["epoch"])), r["was_filled"]) for r in rows] == [
        (T0 + h * 3600, "1" if h == 6 else "0") for h in (0, 2, 4, 6, 7)], body
    assert "not a whole number of span=2h (inferred)" in _texts(body), body


def test_sparse_london_days_with_no_span_are_filled_as_at_one_day(splunk):
    """22, 23, 25, 27 and 29 October 2026, London midnights (item 450).

    Most gaps are two days, one of them an hour longer as the clocks go back.
    """
    times = [1792623600, 1792710000, 1792882800, 1793059200, LONDON_OCT_29]
    rows, text = _left_out_and_given(splunk, _rows_at(times), "Europe/London", "1d")
    assert [(epoch, filled) for epoch, _, filled in rows] == [
        (1792623600, "0"), (1792710000, "0"), (1792796400, "1"), (1792882800, "0"),
        (1792972800, "1"), (1793059200, "0"), (1793145600, "1"), (LONDON_OCT_29, "0")], rows
    assert "not a whole number" not in text, text


# Item 450: two hosts binned at 1h, on hours whose gaps are mostly two hours.
_SPARSE_HOURS = (
    "| makeresults count=16 | streamstats count as n "
    "| eval i=floor((n-1)/2), "
    "_time=%d + 3600*case(i==0, 0, i==1, 2, i==2, 4, i==3, 5, i==4, 7, i==5, 10, "
    "i==6, 12, true(), 13), host=if(n%%2==1, \"web01\", \"web02\"), sourcetype=\"access\" "
    "| stats count by _time, host, sourcetype " % T0
)


def _sparse_hours(splunk, options):
    body = _run(splunk, _SPARSE_HOURS +
                "| fillcontinuous %s by host, sourcetype "
                "| eval epoch=_time | table epoch host sourcetype count" % options)
    rows = [(int(float(r["epoch"])), r["host"], r["count"]) for r in body.get("results", [])]
    return rows, _texts(body)


def test_sparse_hourly_rows_with_no_span_give_the_rows_of_span_1h(splunk):
    rows, text = _sparse_hours(splunk, "")
    assert rows == _sparse_hours(splunk, "span=1h")[0], rows
    assert len(rows) == 28, rows
    assert sorted({epoch for epoch, _, _ in rows}) == [T0 + h * 3600 for h in range(14)], rows
    assert "not a whole number" not in text, text


def test_a_smaller_span_over_maxbuckets_falls_back_to_the_most_common_gap(splunk):
    """1h needs 14 buckets; 2h needs 9, so the search still returns rows."""
    rows, text = _sparse_hours(splunk, "maxbuckets=13")
    assert sorted({epoch for epoch, _, _ in rows}) == [
        T0 + h * 3600 for h in (0, 2, 4, 5, 7, 9, 10, 12, 13)], (rows, text)
    assert "not a whole number of span=2h (inferred)" in text, text


def _with_unusable_times(bad_time):
    """Two rows with no usable _time, written first, then the SPARSE rows."""
    return (
        "| makeresults count=5 | streamstats count as n "
        "| eval _time=case(n<=2, %s, n==5, %d, true(), %d), "
        "host=if(n==4, \"web02\", \"web01\"), count=n*10, tag=if(n<=2, \"p\".n, null()) "
        "| fillcontinuous span=1h by host "
        "| eval epoch=_time | table epoch host count tag" % (bad_time, T0 + 7200, T0))


@pytest.mark.parametrize("bad_time", ["null()", '"garbage"'])
def test_rows_without_a_numeric_time_come_after_the_sorted_rows_unchanged(splunk, bad_time):
    body = _run(splunk, _with_unusable_times(bad_time))
    rows = body.get("results", [])
    # Real rows: web01 at T0 (n=3), web02 at T0 (n=4), web01 at T0+2h (n=5), 3 filled.
    assert len(rows) == 8, rows
    sorted_part, passed = rows[:6], rows[6:]
    assert all(r.get("epoch", "").isdigit() for r in sorted_part), rows
    times = [int(r["epoch"]) for r in sorted_part]
    assert times == sorted(times), rows
    assert [(r["host"], r["count"], r["tag"]) for r in passed] == [
        ("web01", "10", "p1"), ("web01", "20", "p2")], rows
    # Still without a numeric _time: not given a bucket on the way through.
    assert not any(r.get("epoch", "").isdigit() for r in passed), rows
    # And the person is told, with what to do about it.
    advice = (
        "Each row needs one _time value to be filled around: keep _time in every stats by "
        "list, add totals or change _time only after this command, and check any strptime "
        "format."
        if bad_time == "null()" else
        "It is text or not a finite number there: format _time and add totals only after "
        "this command, or turn text back into a time with strptime first.")
    assert _warnings(body) == [
        "fillcontinuous passed through 2 row(s) with no numeric _time. " + advice], body


# Three events two hours apart on one host, binned: the search before stats.
_HOURLY = (
    "| makeresults count=3 | streamstats count as n "
    '| eval _time=%d + (n-1)*7200, host="web01" | bin _time span=1h ' % T0)
_FILL = "| fillcontinuous span=1h by host "

_NONE_FILLED = "fillcontinuous added no rows: it passed through %d row(s) with no numeric _time"
_MISSING = (
    ". Each row needs one _time: keep _time in the stats by list (stats count by _time, host), "
    "rename or remove it only after this command, and check any strptime format.")
_AS_TEXT = (
    ". It is text or not a finite number there: format _time only after this command, or turn "
    "text back into a time with strptime first.")
_BOTH = (
    ": %d without one value, %d not a number. Keep _time in every stats by list, format it and "
    "add totals only after this command, or use strptime on text.")


def _warnings(body):
    return [m.get("text", "") for m in body.get("messages", [])
            if m.get("type") == "WARN" and "_time" in m.get("text", "")]


@pytest.mark.parametrize("before,count,advice", [
    ("| stats count by host ", 1, _MISSING),
    ("| stats count by _time host | rename _time as day ", 3, _MISSING),
    ('| eval _time="" | table _time host ', 3, _MISSING),
    ("| stats values(_time) as _time count by host ", 1, _MISSING),
    # The advice for text, followed with a format that does not match.
    ('| eval day=strftime(_time, "%F %H:%M") | stats count by day host '
     '| eval _time=strptime(day, "%F %H:%M:%S") ', 3, _MISSING),
    ('| eval _time=strftime(_time, "%F %H:00") | stats count by _time host ', 3, _AS_TEXT),
    ('| eval _time=strftime(_time, "%F %H:00") | stats count by _time host | addcoltotals ',
     4, _BOTH % (1, 3)),
    # Python's float() reads 2026_01_01_11 as a number; Splunk does not. The hour keeps three rows.
    ('| eval _time=strftime(_time, "%Y_%m_%d_%H") | stats count by _time host ', 3, _AS_TEXT),
], ids=["left-out-of-by", "renamed", "empty", "several-values", "strptime-format", "strftime",
        "text-and-totals", "strftime-underscores"])
def test_rows_that_all_lack_a_usable_time_come_back_with_the_fix_named(splunk, before, count,
                                                                       advice):
    given = _run(splunk, _HOURLY + before)
    body = _run(splunk, _HOURLY + before + _FILL)

    assert len(body.get("results", [])) == count, body
    assert body["results"] == given["results"]
    assert _warnings(body) == [_NONE_FILLED % count + advice], body


_SOME_FILLED = "fillcontinuous passed through 1 row(s) with no numeric _time"


@pytest.mark.parametrize("totals,advice", [
    ("| addcoltotals ",
     ". Each row needs one _time value to be filled around: keep _time in every stats by "
     "list, add totals or change _time only after this command, and check any strptime "
     "format."),
    ("| appendpipe [stats sum(count) as count by host] ",
     ". Each row needs one _time value to be filled around: keep _time in every stats by "
     "list, add totals or change _time only after this command, and check any strptime "
     "format."),
    ("| addcoltotals labelfield=_time label=Total ",
     ". It is text or not a finite number there: format _time and add totals only after "
     "this command, or turn text back into a time with strptime first."),
], ids=["addcoltotals", "appendpipe", "labelled"])
def test_a_totals_row_before_the_command_is_passed_through_and_the_rest_filled(splunk, totals,
                                                                               advice):
    body = _run(splunk, _HOURLY + "| stats count by _time host " + totals + _FILL)

    rows = body.get("results", [])
    assert [r["count"] for r in rows] == ["1", "0", "1", "0", "1", "3"], body
    assert _warnings(body) == [_SOME_FILLED + advice], body


@pytest.mark.parametrize("spl", [
    "| stats count by _time host " + _FILL,
    "| stats count by _time host " + _FILL + '| eval _time=strftime(_time, "%F %H:00") ',
    "| stats count by _time host " + _FILL + "| rename _time as day ",
    '| eval day=strftime(_time, "%F %H:%M") | stats count by day host '
    '| eval _time=strptime(day, "%F %H:%M") ' + _FILL,
    "| stats count by _time host " + _FILL + "| addcoltotals ",
    "| stats count by _time host " + _FILL + "| addcoltotals labelfield=_time label=Total ",
], ids=["time-in-by", "formatted-after", "renamed-after", "strptime", "totals-after",
        "labelled-totals-after"])
def test_following_the_advice_for_rows_without_a_time_fills_the_gaps(splunk, spl):
    body = _run(splunk, _HOURLY + spl)

    rows = [r for r in body.get("results", []) if r.get("host") == "web01"]
    assert len(rows) == 5, body
    assert [r["count"] for r in rows] == ["1", "0", "1", "0", "1"], body
    assert _warnings(body) == [], body


def _texts(body):
    return " ".join(m.get("text", "") for m in body.get("messages", []))


def test_time_in_the_by_list_is_ignored_and_the_person_is_told(splunk):
    spl = SPARSE + " | fillcontinuous span=1h by %s | eval epoch=_time | table epoch host count"
    plain = _run(splunk, spl % "host")
    by_host = plain.get("results", [])
    assert len(by_host) == 6, by_host
    assert "ignored _time" not in _texts(plain), plain
    for by in ("_time, host", "host, _time", "_time host"):
        body = _run(splunk, spl % by)
        assert body.get("results", []) == by_host, (by, body)
        assert "ignored _time in the group-by list" in _texts(body), (by, body)


# ---------------------------------------------------------------------------
# Rows that are not a whole number of spans apart get a warning (item 321)
# ---------------------------------------------------------------------------

OFF_GRID = (
    "fillcontinuous: real rows at _time %d and %d are not a whole number of "
    "span=1h apart (1 such gap), so filled rows miss them. Run bin _time span=1h "
    "before stats, or match the span to the bin." % (T0, T0 + 5400)
)


def test_rows_ninety_minutes_apart_at_one_hour_are_filled_as_before_and_warned_about(splunk):
    spl = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 5400, 0), host=\"web01\", count=1 "
        "| table _time host count "
        "| fillcontinuous span=1h by host | eval epoch=_time | table epoch host count" % T0
    )
    body = _run(splunk, spl)
    rows = [(int(float(r["epoch"])), r["count"]) for r in body.get("results", [])]
    assert rows == [(T0, "1"), (T0 + 3600, "0"), (T0 + 5400, "1")], body
    assert OFF_GRID in _texts(body), body
    warned = [m for m in body.get("messages", []) if "not a whole number" in m.get("text", "")]
    assert len(warned) == 1 and warned[0].get("type") == "WARN", body
    assert len(OFF_GRID) < 256


def test_unbinned_events_with_no_span_are_warned_about_with_the_inferred_span(splunk):
    spl = (
        "| makeresults count=6 | streamstats count as n "
        "| eval _time=%d + case(n==1, 709, n==2, 6123, n==3, 10001, n==4, 13977, "
        "n==5, 22550, true(), 30911), host=\"web01\" "
        "| stats count by _time, host | fillcontinuous by host" % T0
    )
    body = _run(splunk, spl)
    text = _texts(body)
    assert "not a whole number of span=" in text and "(inferred)" in text, body
    assert "Run bin _time span=" in text and "or match the span to the bin." in text, body
    assert "added " in text, body


# Rows with microsecond timestamps: 4 gaps of 100 us and one of 250 us, so the
# inferred span is 100 us and the last gap is off its grid.
MICROSECOND_ROWS = (
    "| makeresults count=5 | streamstats count as n "
    "| eval _time=%d + case(n==1, 0, n==2, 0.0001, n==3, 0.0002, n==4, 0.0003, "
    "true(), 0.00055), host=\"web01\" | table _time host" % T0
)


def test_an_off_grid_warning_for_a_microsecond_span_writes_it_as_bin_reads_it(splunk):
    body = _run(splunk, MICROSECOND_ROWS + " | fillcontinuous by host")
    text = _texts(body)
    assert "not a whole number of span=100us (inferred) apart" in text, body
    assert "Run bin _time span=100us before stats" in text, body
    assert "0.0001s" not in text, body
    # The advice itself is accepted by bin: it bins the rows rather than
    # returning nothing (bin refuses a bare fraction such as 0.0001s).
    binned = _run(splunk, MICROSECOND_ROWS + " | bin _time span=100us | stats count by host")
    assert [r["count"] for r in binned.get("results", [])] == ["5"], binned


def test_the_microsecond_span_the_warning_names_can_be_given_as_span(splunk):
    # The warning above says span=100us; given back to the command after the
    # bin it advises, it fills the missing 100 us bucket and warns of nothing.
    body = _run(splunk, MICROSECOND_ROWS + " | bin _time span=100us "
                "| stats count by _time host | fillcontinuous span=100us marker=filled by host "
                "| eval t=printf(\"%.4f\", _time - " + str(T0) + ") | table t filled count")
    rows = body.get("results", [])
    assert [r["t"] for r in rows] == ["0.0000", "0.0001", "0.0002", "0.0003", "0.0004",
                                      "0.0005"], body
    assert [r["filled"] for r in rows] == ["0", "0", "0", "0", "1", "0"], body
    assert "not a whole number" not in _texts(body), body


# Rows 1500 us apart with one 2000 us gap: an inferred span that bin has no bin
# for (it takes a part of a second only when it divides one evenly).
ODD_MICROSECOND_ROWS = (
    "| makeresults count=5 | streamstats count as n "
    "| eval _time=%d + case(n==1, 0, n==2, 0.0015, n==3, 0.003, n==4, 0.0045, "
    "true(), 0.0065), host=\"web01\" | table _time host" % T0
)


def _follow(splunk, rows, warning):
    """Run the advice in ``warning`` on ``rows`` with the span copied out of it."""
    advised = re.search(r"Run bin _time span=(\w+) before stats; use span=(\w+) here\.$", warning)
    assert advised, warning
    binned, given = advised.groups()
    return _run(splunk, rows + " | bin _time span=%s | stats count by _time host "
                "| fillcontinuous span=%s by host" % (binned, given))


def test_an_off_grid_warning_never_advises_a_bin_span_that_bin_does_not_run(splunk):
    text = _texts(_run(splunk, ODD_MICROSECOND_ROWS + " | fillcontinuous by host"))
    assert "not a whole number of span=1500us (inferred) apart" in text, text
    assert text.endswith("Run bin _time span=2ms before stats; use span=2ms here."), text
    # Why not 1500us: bin refuses that span, so there are no rows.
    silent = _run(splunk, ODD_MICROSECOND_ROWS + " | bin _time span=1500us | stats count by host")
    assert silent.get("results", []) == [], silent
    followed = _follow(splunk, ODD_MICROSECOND_ROWS, text)
    assert sum(int(r["count"]) for r in followed.get("results", [])) == 5, followed
    assert "not a whole number" not in _texts(followed), followed


@pytest.mark.parametrize("step, near", [("2156.123457", "2156s"), ("1.5", "2s")])
def test_an_off_grid_warning_over_a_second_names_whole_seconds_that_work(splunk, step, near):
    # Four gaps of the step and a last one half as long again, so the step is
    # the inferred span and the last gap is off its grid.
    rows = (
        "| makeresults count=6 | streamstats count as n "
        "| eval _time=%d + if(n==6, 5.5, n-1) * %s, host=\"web01\" | table _time host" % (T0, step)
    )
    text = _texts(_run(splunk, rows + " | fillcontinuous by host"))
    assert text.endswith("Run bin _time span=%s before stats; use span=%s here." % (near, near)), text
    followed = _follow(splunk, rows, text)
    assert sum(int(r["count"]) for r in followed.get("results", []) if r["count"] != "0") == 6, followed
    assert "not a whole number" not in _texts(followed), followed


@pytest.mark.parametrize("span, near", [
    ("3ms", "4ms"), ("600ms", "1s"), ("1500ms", "2s"),
])
def test_a_given_span_bin_has_no_bin_for_is_answered_with_one_it_has(splunk, span, near):
    # The README's examples: two rows 10 ms apart, off the grid of each span.
    rows = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 0.0100007, 0), host=\"web01\" | table _time host" % T0
    )
    text = _texts(_run(splunk, rows + " | fillcontinuous span=%s by host | stats count" % span))
    assert text.endswith("Run bin _time span=%s before stats; use span=%s here." % (near, near)), text
    followed = _follow(splunk, rows, text)
    assert followed.get("results"), followed
    assert "not a whole number" not in _texts(followed), followed


def test_bin_returns_rows_for_every_sub_second_width_the_warning_can_name(splunk):
    widths = (["%dms" % w for w in range(1, 1000) if 1000 % w == 0]
              + ["%dus" % w for w in range(1, 1000) if 1000000 % w == 0])
    probe = ("| makeresults | eval _time=%d | bin _time span=%s "
             "| stats count | eval width=\"%s\"")
    spl = probe % (T0, widths[0], widths[0]) + "".join(
        " | append [ %s ]" % (probe % (T0, w, w)) for w in widths[1:])
    rows = _run(splunk, spl).get("results", [])
    assert {r["width"]: r["count"] for r in rows} == {w: "1" for w in widths}, rows


def test_the_readme_example_rows_get_no_off_grid_warning(splunk):
    body = _run(splunk, SPARSE + " | fillcontinuous span=1h by host")
    assert len(body.get("results", [])) == 6, body
    assert "not a whole number" not in _texts(body), body


def test_rows_binned_at_the_span_get_no_off_grid_warning(splunk):
    spl = (
        "| makeresults count=3 | streamstats count as n "
        "| eval _time=%d + case(n==1, 100, n==2, 3700, true(), 10900), host=\"web01\" "
        "| bin _time span=1h | stats count by _time, host "
        "| fillcontinuous span=1h by host" % T0
    )
    body = _run(splunk, spl)
    assert len(body.get("results", [])) == 4, body
    assert "not a whole number" not in _texts(body), body


def test_a_london_users_daily_rows_across_the_clocks_going_back_get_no_warning(splunk, sandbox):
    client = _london(splunk, sandbox)
    midnights = [LONDON_MIDNIGHT[("oct", d)] for d in (23, 24, 26, 27)]
    params = {"search": _binned_days(midnights), "exec_mode": "oneshot", "count": 0,
              "earliest_time": "0", "latest_time": "+10y"}
    body = client.request("POST", "/services/search/jobs", params)
    assert len(body.get("results", [])) == 5, body
    assert "not a whole number" not in _texts(body), body
    assert "added 1 row(s)" in _texts(body), body


def test_an_off_grid_search_that_also_hits_a_limit_shows_only_the_error(splunk):
    spl = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 5400000, 0), host=\"web01\" "
        "| fillcontinuous span=1s by host" % T0
    )
    body = _run(splunk, spl)
    assert "not a whole number" not in _texts(body), body
    assert "maxbuckets" in _texts(body) or "time buckets" in _texts(body), body


# ---------------------------------------------------------------------------
# Spaces, empty strings and absent fields come back as they went in (#415).
# Values are shown between [ ] by eval, so nothing on the way to the test can
# alter them unseen, and an absent one reads <null>.
# ---------------------------------------------------------------------------

def _show(*fields):
    return "".join(
        ' | eval %s_shown=if(isnull(%s), "<null>", "[".%s."]"), %s_len=coalesce(len(%s), -1)'
        % (f, f, f, f, f) for f in fields)


# One row per value in v; h names the row. m is a multivalue with blank and
# empty members.
AWKWARD_ROWS = (
    "| makeresults count=14 | streamstats count as n "
    "| eval _time=%d, h=\"h\".n, v=case("
    "n==1, \" x \", n==2, \"\", n==3, null(), n==4, urldecode(\"%%09t%%09\"), "
    "n==5, \"a,b \", n==6, \" q\\\"r \", n==7, \"p$q \", n==8, urldecode(\"c%%0Dd\"), "
    "n==9, urldecode(\"e%%0Af\"), n==10, urldecode(\"%%C2%%A0n%%C2%%A0\"), "
    "n==11, \" \", n==12, \"$a$;$b$\", n==13, \"\\\"\\\"\", n==14, \",\\\"\\\",\"), "
    "m=mvappend(\" a \", \"\", \"b \"), _raw=\"  raw \".n.\"  \" "
    "| fields - n" % T0
)


def test_real_rows_come_back_with_the_same_spaces_empty_strings_and_absent_fields(search):
    show = (_show("v") + ' | eval m_shown="[".mvjoin(m, "|")."]", m_count=mvcount(m), '
                         'raw_shown="["._raw."]" '
                         '| table h v_shown v_len m_shown m_count raw_shown')
    without = search(AWKWARD_ROWS + show)
    with_command = search(AWKWARD_ROWS + " | fillcontinuous span=1h by h" + show)

    by_h = {row["h"]: row for row in with_command}
    assert len(with_command) == len(without) == 14, with_command
    assert by_h == {row["h"]: row for row in without}
    # The input really is what the test says it is.
    assert (by_h["h1"]["v_shown"], by_h["h1"]["v_len"]) == ("[ x ]", "3"), by_h["h1"]
    assert (by_h["h2"]["v_shown"], by_h["h2"]["v_len"]) == ("[]", "0"), by_h["h2"]
    assert (by_h["h3"]["v_shown"], by_h["h3"]["v_len"]) == ("<null>", "-1"), by_h["h3"]
    assert by_h["h1"]["m_shown"] == "[ a ||b ]", by_h["h1"]
    assert by_h["h1"]["raw_shown"] == "[  raw 1  ]", by_h["h1"]


def test_a_field_name_with_edge_spaces_is_kept(search):
    rows = search(
        "| makeresults | eval _time=%d, h=\"a\", v=\"1\" | rename v as \" c \" "
        "| fillcontinuous span=1h by h | foreach * [ eval names=mvappend(names, \"[<<FIELD>>]\") ] "
        "| eval names=mvjoin(names, \"\") | table names" % T0)
    assert "[ c ]" in rows[0]["names"], rows


# Five series at T0 and a lone real row for "a" at T0+2h: four or five filled
# rows in each later bucket.
EDGE_SERIES = (
    "| makeresults count=6 | streamstats count as n "
    "| eval _time=%d + if(n==6, 7200, 0), "
    "h=case(n==1, \" a\", n==2, \"a\", n==3, \"a \", n==4, \"\", n==6, \"a\"), count=n "
    "| fields - n" % T0
)
EDGE_VALUES = ["<null>", "[]", "[ a]", "[a]", "[a ]"]


def _by_time(rows):
    out = {}
    for row in rows:
        out.setdefault(int(float(row["epoch"])) - T0, []).append(row["h_shown"])
    return out


def test_series_differing_by_edge_spaces_or_empty_and_absent_are_each_filled(search):
    rows = search(EDGE_SERIES + " | fillcontinuous span=1h by h" + _show("h")
                  + " | eval epoch=_time | table epoch h_shown count")
    by_time = _by_time(rows)
    assert set(by_time) == {0, 3600, 7200}, rows
    assert sorted(by_time[0]) == sorted(EDGE_VALUES), rows
    # Every series once in each bucket, with its own value, in one order.
    assert by_time[3600] == by_time[7200], rows
    assert sorted(by_time[3600]) == sorted(EDGE_VALUES), rows
    assert by_time[3600].index("<null>") < by_time[3600].index("[]"), rows
    assert sorted(r["count"] for r in rows) == sorted(["1", "2", "3", "4", "5", "6"] + ["0"] * 9)


def test_edge_space_and_empty_values_keep_the_stats_order_in_every_bucket(search):
    base = _order_input(
        8, 'h=case(n==1,"a ",n==2,"a",n==3," a",n==4,"",n==5,urldecode("%09a"),'
           'n==6,"B",n==7," ",true(),"a") | stats count by _time h')
    show = _show("h") + " | eval epoch=_time | table epoch h_shown"
    stats_order = _by_time(search(base + show))[0]
    assert stats_order == ["[]", "[\ta]", "[ ]", "[ a]", "[B]", "[a]", "[a ]"]

    by_time = _by_time(search(base + " | fillcontinuous span=1h by h" + show))
    assert by_time == {0: stats_order, 3600: stats_order, 7200: stats_order}


@pytest.mark.parametrize("merge,values", [
    # The two ways the README gives to make such series one again.
    ("eval h=trim(h)", ["<null>", "[]", "[a]"]),
    ('eval h=coalesce(h, "")', ["[]", "[ a]", "[a]", "[a ]"]),
])
def test_the_readmes_ways_to_merge_such_series_work_through_stats(search, merge, values):
    rows = search(EDGE_SERIES + " | %s | stats sum(count) as count by _time, h" % merge
                  + " | fillcontinuous span=1h by h" + _show("h")
                  + " | eval epoch=_time | table epoch h_shown count")
    by_time = _by_time(rows)
    # stats drops the rows with no h at all, which trim leaves absent.
    expected = [v for v in values if v != "<null>"]
    assert sorted(by_time[3600]) == sorted(expected), rows


@pytest.mark.parametrize("fillvalue,shown,length", [
    (" - ", "[ - ]", "3"),
    (" ", "[ ]", "1"),
    ("", "<null>", "-1"),
])
def test_a_fillvalue_keeps_its_spaces_and_an_empty_one_is_null(search, fillvalue, shown, length):
    rows = search(SPARSE + ' | fillcontinuous span=1h fillvalue="%s" by host' % fillvalue
                  + _show("count") + " | eval epoch=_time | table epoch host count_shown count_len")
    filled = [r for key, r in _grid(rows).items() if key not in REAL_KEYS]
    assert len(filled) == 3, rows
    assert {(r["count_shown"], r["count_len"]) for r in filled} == {(shown, length)}, filled


def test_spaces_empty_strings_and_absent_fields_survive_a_multi_chunk_result(search):
    """60,000 rows, so more than one input and output chunk.

    makeresults alone stops at 50,000 rows, hence the mvexpand.
    """
    base = (
        "| makeresults count=30000 | eval k=mvrange(0,2) | mvexpand k "
        "| streamstats count as n "
        "| eval _time=%d + 3600*(n%%2), h=\"h\".floor((n-1)/2), "
        "v=case(n%%3==0, \"\", n%%3==1, \" v \") | fields - n k " % T0
    )
    kinds = (' | eval kind=case(isnull(v), "absent", v=="", "empty", v==" v ", "spaced", '
             'true(), "other") | stats count by kind')
    without = {r["kind"]: r["count"] for r in search(base + kinds)}
    with_command = {r["kind"]: r["count"]
                    for r in search(base + "| fillcontinuous span=1h by h" + kinds)}
    assert without == {"absent": "20000", "empty": "20000", "spaced": "20000"}
    assert with_command == without


def test_splunk_turns_a_carriage_return_and_line_feed_into_a_line_feed(search):
    """What the README says is not kept. The command is given both characters."""
    rows = ("| makeresults | eval _time=%d, h=\"a\", v=urldecode(\"a%%0D%%0Ab\")" % T0)
    show = " | eval v_len=len(v) | table v_len"
    assert search(rows + show)[0]["v_len"] == "4"
    assert search(rows + " | fillcontinuous span=1h by h" + show)[0]["v_len"] == "3"


# ---------------------------------------------------------------------------
# NUL characters (#504). Splunk passes them to a command, and Python's csv
# reader refuses one before 3.11. Shown by lengths and comparisons made in SPL,
# so nothing on the way to the test can alter a value unseen.
# ---------------------------------------------------------------------------

def test_a_nul_in_a_value_and_in_a_group_by_value_comes_back(search):
    base = (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + 7200*(n-1), g=urldecode(\"g%%00h\"), u=urldecode(\"a%%00b\") "
        "| fields - n " % T0
    )
    show = (
        ' | eval epoch=_time, g_len=len(g), g_ok=if(g==urldecode("g%00h"), 1, 0), '
        'u_len=len(u), u_ok=if(u==urldecode("a%00b"), 1, 0) '
        '| table epoch g_len g_ok u_len u_ok'
    )
    as_sent = {"g_len": "3", "g_ok": "1", "u_len": "3", "u_ok": "1"}
    without = {int(float(r.pop("epoch"))) - T0: r for r in search(base + show)}
    assert without == {0: as_sent, 7200: as_sent}

    rows = search(base + "| fillcontinuous span=1h by g" + show)
    with_command = {int(float(r.pop("epoch"))) - T0: r for r in rows}
    assert {0: with_command[0], 7200: with_command[7200]} == without, rows
    # The filled row carries its series' value, the NUL in it.
    assert with_command[3600] == {"g_len": "3", "g_ok": "1", "u_len": "1", "u_ok": "0"}, rows
    assert len(rows) == 3, rows


def test_splunk_cuts_a_multivalue_at_a_nul_and_the_readmes_way_keeps_it(search):
    """What the README says is not kept, and its way round it."""
    # m holds a NUL in its second value, k in its first; e is an empty string.
    rows = (
        '| makeresults | eval _time=%d, h="a", m=mvappend("q", urldecode("p%%00a"), "r"), '
        'k=mvappend(urldecode("p%%00a"), "q"), e="" ' % T0
    )
    show = (
        ' | eval m_count=coalesce(mvcount(m), 0), m_len=len(mvjoin(m, "/")), '
        'k_count=coalesce(mvcount(k), 0), e_kind=case(isnull(e), "absent", e=="", "empty") '
        '| table m_count m_len k_count e_kind'
    )
    sent = {"m_count": "3", "m_len": "7", "k_count": "2", "e_kind": "empty"}
    fill_it = " | fillcontinuous span=1h by h"
    assert search(rows + show) == [sent]
    assert search(rows + fill_it + show) == [
        {"m_count": "1", "m_len": "1", "k_count": "0", "e_kind": "empty"}]

    way = (
        ' | eval m=mvjoin(m, "|"), k=mvjoin(k, "|"), e=mvjoin(e, "|")' + fill_it
        + ' | eval m=split(m, "|"), k=split(k, "|"), e=split(e, "|")'
    )
    assert search(rows + way + show) == [dict(sent, e_kind="absent")]


# ---------------------------------------------------------------------------
# A day typed in hours is bin's fixed grid, not local days (#454)
# ---------------------------------------------------------------------------

# 29 September to 9 November 2026: the clocks go back inside it in London
# (25 October, 01:00 UTC) and in New York (1 November, 06:00 UTC).
HOURS_WINDOW = (1790700000, 1794200000)
CLOCKS_BACK = {"Europe/London": 1792890000, "America/New_York": 1793512800}


def _noon_rows(first, count, every=86400):
    """SPL: ``count`` `web01` rows, ``every`` seconds apart from ``first``."""
    return ("| makeresults count=%d | streamstats count as n "
            "| eval _time=%d + %d*(n-1), host=\"web01\" " % (count, first, every))


def _epochs_of(splunk, spl, tz, window=None):
    earliest, latest = (str(window[0]), str(window[1])) if window else (None, None)
    body = _run(splunk, spl + " | eval epoch=_time | table epoch",
                earliest=earliest, latest=latest, tz=tz)
    return [int(float(row["epoch"])) for row in body.get("results", [])]


@pytest.mark.parametrize("zone", sorted(CLOCKS_BACK))
def test_a_24h_span_gives_timecharts_buckets_past_a_clock_change(splunk, zone):
    """The data is all before the change: the added rows were an hour off after it."""
    rows = _noon_rows(1790800000, 3)
    timechart = _epochs_of(splunk, rows + "| timechart span=24h count", zone, HOURS_WINDOW)
    filled = _epochs_of(
        splunk, rows + "| bin _time span=24h | stats count by _time host "
        "| fillcontinuous span=24h start=earliest end=latest by host", zone, HOURS_WINDOW)
    assert min(timechart) < CLOCKS_BACK[zone] < max(timechart), timechart
    assert filled == timechart


def test_a_48h_span_extended_by_end_is_on_bins_buckets(splunk):
    """New York: bin over every day says where the buckets are."""
    first, end = 1793203200, 1793966400         # 28 October to 6 November 2026
    zone = "America/New_York"
    binned = _epochs_of(
        splunk, _noon_rows(first, (end - first) // 43200, 43200)
        + "| bin _time span=48h | stats count by _time", zone)
    filled = _epochs_of(
        splunk, _noon_rows(first, 3) + "| bin _time span=48h | stats count by _time host "
        "| fillcontinuous span=48h end=%d by host" % end, zone)
    assert binned[0] < CLOCKS_BACK[zone] < binned[-1], binned
    assert filled == binned


def test_rows_binned_at_1d_and_filled_with_24h_stay_on_local_midnight(splunk):
    zone = "America/New_York"
    found = []
    for span in ("24h", "1d"):
        body = _run(splunk, _noon_rows(1793203200, 3)
                    + "| bin _time span=1d | stats count by _time host "
                    "| fillcontinuous span=%s end=1793966400 by host "
                    "| eval epoch=_time, local=strftime(_time, \"%%H:%%M\") "
                    "| table epoch local" % span, tz=zone)
        found.append([(int(float(r["epoch"])), r["local"]) for r in body.get("results", [])])
    assert found[0] == found[1], found
    assert found[0][0][0] < CLOCKS_BACK[zone] < found[0][-1][0], found
    assert {local for _, local in found[0]} == {"00:00"}, found


def test_a_london_winter_day_filled_with_24h_is_extended_at_the_typed_unit(splunk):
    """Local midnight is midnight UTC there, so the row cannot show which bin."""
    row = "| makeresults | eval _time=1793534400, host=\"web01\" "    # 1 November, noon
    spl = (row + "| bin _time span=1d | stats count by _time host "
           "| fillcontinuous span=24h start=1792700000 by host "
           "| eval epoch=_time, local=strftime(_time, \"%H:%M\") | table epoch local")
    body = _run(splunk, spl, tz="Europe/London")
    rows = [(int(float(r["epoch"])), r["local"]) for r in body.get("results", [])]
    assert [epoch for epoch, _ in rows] == list(range(1792627200, 1793491200 + 1, 86400)), rows
    assert rows[0][1] == "01:00" and rows[-1][1] == "00:00", rows


def test_the_off_grid_warning_repeats_a_span_typed_as_24h(splunk):
    body = _run(splunk, _noon_rows(1793232000, 2, 129600)
                + "| stats count by _time host | fillcontinuous span=24h by host")
    text = _texts(body)
    assert "of span=24h apart" in text, body
    assert "Run bin _time span=24h before stats" in text, body


# ---------------------------------------------------------------------------
# A group-by field that only fillcontinuous names, over events (#457)
# ---------------------------------------------------------------------------
# Splunk leaves an extracted field off the rows when no command asks for it (one
# made by eval arrives unasked). `extract` over an eval-made _raw shows that with
# no index: T0 and T0+2h, so a 1h grid is three buckets per series.

def _events(raw='"widget=w".n." size=4"'):
    return (
        "| makeresults count=2 | streamstats count as n "
        "| eval _time=%d + if(n==2, 7200, 0), _raw=%s "
        "| fields _time _raw | extract pairdelim=\" \" kvdelim=\"=\"" % (T0, raw))


@pytest.mark.parametrize("command", [
    "fillcontinuous span=1h by widget", "fillgaps span=1h by=widget"])
def test_an_extracted_group_by_field_no_other_command_names_is_filled(search, command):
    """It was refused as a field no row has (up to 1.1.36)."""
    rows = search(_events() + " | %s | stats count" % command)
    assert [row["count"] for row in rows] == ["6"], rows


def test_every_group_by_field_arrives_when_a_later_command_names_only_one(search):
    rows = search(
        _events('"widget=w".n." colour=c".n." size=4"')
        + " | fillcontinuous span=1h by widget, colour | stats count by widget")
    assert {r["widget"]: r["count"] for r in rows} == {"w1": "3", "w2": "3"}, rows


def test_an_extracted_group_by_field_arrives_before_a_non_reporting_command(search):
    """Index events: the makeresults ones above are not refused before `tail`."""
    rows = search(
        "search index=_internal sourcetype=splunkd earliest=-1h@h latest=@h "
        "| head 500 | bin _time span=5m | fillcontinuous span=5m by component | tail 1")
    assert len(rows) == 1 and rows[0].get("component"), rows


def test_indexed_events_are_grouped_by_host_when_no_other_command_names_it(search):
    """host is a default field, not an extracted one; it was left off as well."""
    rows = search(
        "search index=_internal sourcetype=splunkd earliest=-1h@h latest=@h "
        "| head 500 | bin _time span=5m | fillcontinuous span=5m by host | stats count")
    # At least: a quiet five minutes among the 500 events would add a row.
    assert len(rows) == 1 and int(rows[0]["count"]) >= 500, rows


def test_a_field_only_a_later_command_names_still_arrives_with_its_values(search):
    rows = search(
        _events() + " | fillcontinuous span=1h by widget | stats count sum(size) as total")
    assert [(r["count"], r["total"]) for r in rows] == [("6", "8")], rows


def test_as_the_last_command_the_real_events_keep_their_other_fields(search):
    rows = search(_events() + " | fillcontinuous span=1h by widget")
    assert len(rows) == 6, rows
    real = [r for r in rows if "_raw" in r]
    assert sorted((r["_raw"], r["widget"], r["size"]) for r in real) == [
        ("widget=w1 size=4", "w1", "4"), ("widget=w2 size=4", "w2", "4")], rows


def test_aggregates_and_span_are_kept_after_bin_and_stats(search):
    # stats leaves no _span to be seen, so one is set here.
    spl = (
        "| makeresults count=3 | streamstats count as n "
        "| eval _time=%d + if(n==3, 7200, 0), host=if(n==2, \"b\", \"a\"), v=n "
        "| bin _time span=1h | stats count avg(v) as mean by _time host "
        "| eval _span=3600 | fillcontinuous span=1h by host" % T0)
    last = search(spl)
    assert len(last) == 6, last
    assert sorted((r["count"], r["mean"]) for r in last) == [
        ("0", "0")] * 3 + [("1", "1"), ("1", "2"), ("1", "3")], last
    assert [r.get("_span") for r in last] == ["3600"] * 6, last


def test_a_group_by_field_no_event_has_is_still_refused_by_name(splunk):
    text = _error_text(splunk, _events() + " | fillcontinuous span=1h by zzzz | stats count")
    assert "cannot group by zzzz" in text, text
    assert "no row with a _time has that field" in text, text


@pytest.mark.parametrize("events", [
    _events() + " | rename widget as \"a=b\"",
    "search index=_internal sourcetype=splunkd earliest=-1h@h latest=@h "
    "| head 500 | rename component as \"a=b\"",
])
def test_a_quoted_name_with_an_equals_sign_stays_on_events(search, events):
    """The name goes to splunkd in the command's required fields."""
    rows = search(events + " | bin _time span=1h | fillcontinuous span=1h by \"a=b\" | tail 1")
    assert len(rows) == 1 and rows[0].get("a=b"), rows


def test_a_quoted_name_with_a_comma_is_asked_for_as_one_field(search):
    rows = search(
        _events() + " | rename widget as \"Region, Zone\" "
        "| fillcontinuous span=1h by \"Region, Zone\" | stats count")
    assert [row["count"] for row in rows] == ["6"], rows


# ---------------------------------------------------------------------------
# Rows added between events leave Splunk's own event fields empty (#459)
# ---------------------------------------------------------------------------
# Real events, one in every third minute of half an hour, so that at span=1m the
# command adds the two minutes between each pair. The window is fixed when the
# module is read and ends two minutes back, so two searches see the same events.

_END = int(time.time()) // 60 * 60 - 120
_SPARSE_EVENTS = (
    "search index=_internal sourcetype=splunkd_access earliest=%d latest=%d "
    "| eval minute=floor(_time/60) | where minute%%3=0 | dedup minute "
    "| bin _time span=1m | fields - minute" % (_END - 1800, _END))


def _real_and_added(search, spl):
    """The two rows of a `stats ... by filled`, so that rows were added."""
    rows = {row["filled"]: row for row in search(spl)}
    assert set(rows) == {"0", "1"}, rows
    return rows["0"], rows["1"]


def test_rows_added_between_events_have_no_value_in_splunks_own_fields(search):
    fields = ("source", "sourcetype", "index", "splunk_server", "punct", "linecount",
              "date_minute")
    real, added = _real_and_added(search, _SPARSE_EVENTS + (
        " | fillcontinuous span=1m marker=filled by host | stats count %s "
        "count(status) as status values(status) as statuses by filled"
        % " ".join("count(%s) as %s" % (name, name) for name in fields)))
    # The real events come back with all of them.
    assert [real[name] for name in fields] == [real["count"]] * len(fields), real
    assert [added.get(name) for name in fields] == ["0"] * len(fields), added
    # A field extracted from the event's text is filled as before.
    assert (added["status"], added["statuses"]) == (added["count"], "0"), added


@pytest.mark.parametrize("field", ["source", "index"])
def test_stats_by_an_event_field_counts_only_the_real_events(search, field):
    """It reported a source and an index called 0 (up to 1.1.38)."""
    events = search(_SPARSE_EVENTS + " | stats count by %s" % field)
    filled = search(_SPARSE_EVENTS
                    + " | fillcontinuous span=1m by host | stats count by %s" % field)
    assert events and filled == events, filled


def test_a_grouped_event_field_is_carried_onto_the_added_rows(search):
    _, added = _real_and_added(search, _SPARSE_EVENTS + (
        " | fillcontinuous span=1m marker=filled by source "
        "| stats count count(source) as source count(index) as index by filled"))
    assert (added["source"], added["index"]) == (added["count"], "0"), added


def test_a_typed_fillvalue_does_not_bring_the_event_fields_back(search):
    _, added = _real_and_added(search, _SPARSE_EVENTS + (
        ' | fillcontinuous span=1m fillvalue="none" marker=filled by host '
        "| stats count count(source) as source values(status) as status by filled"))
    assert (added["source"], added["status"]) == ("0", "none"), added


def test_fillnull_after_the_command_gives_an_event_field_a_value(search):
    """The README's way to put one there."""
    _, added = _real_and_added(search, _SPARSE_EVENTS + (
        " | fillcontinuous span=1m marker=filled by host | fillnull value=0 source "
        "| stats values(source) as source by filled"))
    assert added["source"] == "0", added


@pytest.mark.parametrize("before", [
    "stats dc(source) as source by _time, host",
    "table _time source host",
    "fields - _raw _cd _indextime _bkt _serial _si _sourcetype",
])
def test_results_keep_the_fill_value_in_a_field_named_source(search, before):
    _, added = _real_and_added(search, _SPARSE_EVENTS + (
        " | %s | fillcontinuous span=1m marker=filled by host "
        "| stats values(source) as source by filled" % before))
    assert added["source"] == "0", added


@pytest.mark.parametrize("before", [
    "stats values(_raw) as _raw dc(source) as source by _time, host",
    "table _time *",
])
def test_rows_that_still_carry_a_hidden_field_count_as_events(search, before):
    """Unlike a table of named fields, table with * keeps the hidden ones."""
    _, added = _real_and_added(search, _SPARSE_EVENTS + (
        " | %s | fillcontinuous span=1m marker=filled by host "
        "| stats count count(source) as source by filled" % before))
    assert added["source"] == "0" and added["count"] != "0", added


# ---------------------------------------------------------------------------
# Real-time searches (#486). A real-time search does not finish by itself, and
# splunkd leaves the command out of its previews: rows are added once it is
# stopped. Each test asserts what state the job is in when it looks.
# ---------------------------------------------------------------------------

# Two rows two hours apart, made from whatever the window holds: stats answers
# with one row even over no events. `made` is the window's end, which moves, so
# it tells one refresh from the next.
_RT_ROWS = (
    "search index=_internal | stats count as c | eval n=mvrange(0,2) | mvexpand n "
    "| eval _time=%d+n*7200, host=\"a\", count=n+1 "
    "| addinfo | eval made=info_max_time | table _time host count made" % T0
)
_RT_AFTER = " | eval epoch=_time | table epoch host count f made"


@contextlib.contextmanager
def _job(splunk, spl, earliest="rt-5m", latest="rt"):
    sid = splunk.request("POST", "/services/search/jobs", {
        "search": spl, "earliest_time": earliest, "latest_time": latest, "preview": "true"})["sid"]
    try:
        yield "/services/search/jobs/" + sid
    finally:
        splunk.request("DELETE", "/services/search/jobs/" + sid)


def _looks(splunk, job, seconds=90):
    """(job's state, its preview) about every second until the deadline."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(1)
        state = splunk.request("GET", job)["entry"][0]["content"]
        yield state, splunk.request("GET", job + "/results_preview", {"count": 0})
    raise AssertionError("the search did not get there within %d seconds" % seconds)


def _said(state, preview):
    return [m["text"] for m in (state.get("messages") or []) + (preview.get("messages") or [])]


def _assert_running_real_time(state):
    assert state["isRealTimeSearch"] and not state["isDone"], state["dispatchState"]


def _refreshes(splunk, job, count=4):
    """The job at `count` refreshes that hold rows: (state, preview, rows)."""
    seen = {}
    for state, preview in _looks(splunk, job):
        _assert_running_real_time(state)
        rows = preview.get("results") or []
        made = {row.get("made") for row in rows} - {None, "0"}
        if not made:
            continue
        seen[max(made)] = (state, preview, rows)
        if len(seen) == count:
            return list(seen.values())


def _stop(splunk, job):
    """Stop the search, as the search page's Stop button does: (the job's state, its results)."""
    splunk.request("POST", job + "/control", {"action": "finalize"})
    for state, preview in _looks(splunk, job):
        if state["isDone"]:
            return state, preview


def test_a_real_time_search_shows_the_added_rows_once_it_is_stopped(splunk):
    """The README says it shows none while it runs: should this go red there, splunkd has begun to run the command."""
    spl = _RT_ROWS + " | fillcontinuous span=1h marker=f start=earliest end=latest by host" + _RT_AFTER
    with _job(splunk, spl) as job:
        refreshes = _refreshes(splunk, job, count=3)
        state, results = _stop(splunk, job)

    for running, preview, rows in refreshes:
        assert [(int(float(r["epoch"])), r["count"], r.get("f")) for r in rows] == [
            (T0, "1", None), (T0 + 7200, "2", None)], rows
        assert not [text for text in _said(running, preview) if "fillcontinuous" in text], _said(running, preview)
    assert [(int(float(r["epoch"])), r["count"], r["f"]) for r in results["results"]] == [
        (T0, "1", "0"), (T0 + 3600, "0", "1"), (T0 + 7200, "2", "0")], results["results"]
    said = _said(state, results)
    assert ("fillcontinuous start=earliest: a real-time search gives the command no earliest "
            "time, so filling starts at the first bucket with data.") in said, said
    assert ("fillcontinuous end=latest: a real-time search gives the command no latest "
            "time, so filling ends at the last bucket with data.") in said, said
    assert START_NOTE not in said and END_NOTE not in said, said


@pytest.mark.parametrize("option,expected", [
    ("maxbuckets=1", "would need more than 1 time buckets"),
    ("maxrows=2", "over the 2 row limit"),
])
def test_a_stopped_real_time_search_over_a_limit_shows_the_limits_message_and_no_rows(splunk, option, expected):
    spl = _RT_ROWS + " | fillcontinuous span=1h marker=f %s by host" % option + _RT_AFTER
    with _job(splunk, spl) as job:
        _refreshes(splunk, job, count=1)
        # Asked for the rows of a search that ended in an error, splunkd answers with the error.
        with pytest.raises(SplunkError) as refused:
            _stop(splunk, job)
        state = splunk.request("GET", job)["entry"][0]["content"]

    assert expected in str(refused.value)
    assert [text for text in _said(state, {}) if expected in text], state.get("messages")


def test_the_preview_of_an_ordinary_running_search_has_no_added_rows(splunk):
    """Previews of other searches are half read: filling one would show false gaps."""
    spl = ("search index=_internal | bin _time span=1m | stats count by _time, sourcetype "
           "| fillcontinuous span=1m marker=f by sourcetype")
    with _job(splunk, spl, earliest="-30d", latest="now") as job:
        for state, preview in _looks(splunk, job):
            assert not state["isDone"], "the search finished before a preview with rows was read"
            if preview.get("results"):
                break

    assert not state["isRealTimeSearch"]
    assert "f" not in [field["name"] for field in preview["fields"]], preview["fields"]


# ---------------------------------------------------------------------------
# An added row writes _time as the real rows do (item 512)
# ---------------------------------------------------------------------------

# Two hosts binned at 250ms. The whole second T0+1 has no real row.
_QUARTER_SECONDS = (
    "| makeresults count=4 | streamstats count as n "
    "| eval _time=%d + case(n==1,0, n==2,0.25, n==3,0.75, n==4,1.25), "
    "host=if(n==1 OR n==3, \"a\", \"b\") "
    "| bin _time span=250ms | stats count by _time host "
    "| fillcontinuous span=250ms by host" % T0
)
# Rows never binned, written with three decimals, filled a second at a time.
_THREE_DECIMALS = (
    "| makeresults count=4 | streamstats count as n "
    "| eval _time=%d + case(n==1,0, n==2,1, n==3,3, n==4,4), "
    "host=if(n==1 OR n==3, \"a\", \"b\"), _time=printf(\"%%.3f\", _time), count=1 "
    "| table _time host count "
    "| fillcontinuous span=1s by host" % T0
)


@pytest.mark.parametrize("spl,buckets", [(_QUARTER_SECONDS, 6), (_THREE_DECIMALS, 5)],
                         ids=["250ms", "three-decimals-1s"])
def test_stats_by_time_sees_one_group_per_filled_bucket(search, spl, buckets):
    rows = search(spl + " | stats dc(host) as hosts by _time")

    assert [row["hosts"] for row in rows] == ["2"] * buckets, rows


def test_xyseries_gets_one_row_per_filled_bucket_with_no_empty_cell(search):
    rows = search(_QUARTER_SECONDS + " | xyseries _time host count")

    assert len(rows) == 6, rows
    assert all(row.get("a") in ("0", "1") and row.get("b") in ("0", "1") for row in rows), rows


@pytest.mark.parametrize("span,step,made", [
    ("250ms", 0.25, "bin _time span=250ms"),
    ("100ms", 0.1, "bin _time span=100ms"),
    ("100us", 0.0001, "bin _time span=100us"),
    ("1s", 1, "eval _time=printf(\"%.3f\", _time)"),
])
def test_added_rows_write_time_as_splunk_writes_the_real_rows(search, span, step, made):
    """Against Splunk's own text for the same six buckets, a whole second among them."""
    def texts(count, offset, then=""):
        return [row["t"] for row in search(
            "| makeresults count=%d | streamstats count as n | eval host=\"a\", _time=%d + %s * %s "
            "| %s %s | eval t=_time.\"\" | table t" % (count, T0, offset, step, made, then))]

    real = texts(6, "(n-3)")
    # Premise: six buckets, each written with decimals.
    assert len(set(real)) == 6 and all("." in text for text in real), real

    # Only the first and the last are real; the four between are added.
    assert texts(2, "if(n==1, -2, 3)", "| fillcontinuous span=%s by host" % span) == real
