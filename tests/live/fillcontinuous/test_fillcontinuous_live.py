"""Live tests for fillcontinuous on a real Splunk instance.

The unit suite proves the algorithm; these prove the packaged command is
registered, runs under splunkd's Python, and returns what the README promises.
Input is synthesised with makeresults, so no index or seed data is needed.
"""

import urllib.parse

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
    so the user's tz is set rather than relying on the server's (UTC on the dev box).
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
# The bucket-limit error
# ---------------------------------------------------------------------------

def _error_text(splunk, spl):
    """The error text a user sees when a search fails, however splunkd reports it.

    A runtime error from a search command arrives either as an HTTP error
    (the text is in the exception) or as a normal response whose ``messages``
    carry it; both are folded into one string so the test asserts on what the
    user reads, not on the transport.
    """
    try:
        body = splunk.request(
            "POST", "/services/search/jobs",
            {"search": spl, "exec_mode": "oneshot", "count": 0,
             "earliest_time": "-24h", "latest_time": "now"},
        )
    except SplunkError as exc:
        return "%s %s" % (exc, exc.body or "")
    return " ".join(m.get("text", "") for m in body.get("messages", []))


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
