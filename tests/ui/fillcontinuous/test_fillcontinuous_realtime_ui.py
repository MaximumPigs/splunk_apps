"""What a person sees of fillcontinuous in a real-time search: the search page and a dashboard panel (#486).

A real-time search does not finish by itself, so both show its preview, and splunkd leaves the
command out of previews. The app has no page of its own: the dashboards are made for the test,
in Splunk's search app, and always deleted.
"""

import time
from urllib.parse import urlencode
from xml.sax.saxutils import escape

import pytest

T0 = 1767225600
# Two rows two hours apart, made from whatever the window holds: stats answers with one row even
# over no events. `made` is the window's end, which moves, so it tells one refresh from the next.
BASE = ("index=_internal | stats count as c | eval n=mvrange(0,2) | mvexpand n "
        "| eval _time=%d+n*7200, host=\"a\", count=n+1 | addinfo | eval made=info_max_time "
        "| table _time host count made" % T0)
FILL = "fillcontinuous span=1h marker=f by host | eval epoch=_time | table epoch host count f made"
SPL = BASE + " | " + FILL
FILLED = [[str(T0), "a", "1", "0"], [str(T0 + 3600), "a", "0", "1"], [str(T0 + 7200), "a", "2", "0"]]
UNFILLED = [[str(T0), "a", "1", ""], [str(T0 + 7200), "a", "2", ""]]
VIEWS = "/servicesNS/nobody/search/data/ui/views"

# `.results-table` is on the table of the search page and of a dashboard panel; their other classes differ.
# The rows of the results table once they are the ones wanted, from a refresh other than `last`; else null.
_ROWS_JS = """([wanted, last]) => {
    const rows = [...document.querySelectorAll('.results-table tbody tr')]
        .map(tr => [...tr.querySelectorAll('td')].map(td => td.innerText.trim()));
    const made = rows.length ? rows[0][4] : null;
    const shown = JSON.stringify(rows.map(row => row.slice(0, 4)));
    return made && made !== last && shown === JSON.stringify(wanted) ? {made: made} : null;
}"""


def _assert_shown_at_two_refreshes(page, wanted):
    first = page.wait_for_function(_ROWS_JS, arg=[wanted, None], timeout=90000).json_value()
    second = page.wait_for_function(_ROWS_JS, arg=[wanted, first["made"]], timeout=90000).json_value()
    assert float(second["made"]) > float(first["made"]), (first, second)


@pytest.fixture
def dashboard(sandbox):
    """Makes a dashboard whose one panel is the search above over ``earliest`` to ``latest``; returns its name.

    With ``based`` the command stands in a search of its own that uses the rest as its base search.
    """
    made = []

    def make(earliest, latest, more="", based=False):
        name = "splktest_fillcontinuous_rt_%d" % int(time.time() * 1000)
        search = ("<search%s><query>%s</query><earliest>%s</earliest><latest>%s</latest>%s</search>"
                  % (' id="live"' if based else "", escape(BASE if based else SPL), earliest, latest, more))
        panel = "<row><panel><table>%s</table></panel></row>" % (
            "<search base=\"live\"><query>%s</query></search>" % escape(FILL) if based else search)
        xml = "<dashboard version=\"1.1\"><label>%s</label>%s%s</dashboard>" % (name, search if based else "", panel)
        sandbox.client.request("POST", VIEWS, {"name": name, "eai:data": xml})
        made.append(name)
        return name

    yield make
    for name in made:
        sandbox.client.request("DELETE", "%s/%s" % (VIEWS, name))


def test_the_search_page_shows_no_added_rows_while_a_real_time_search_runs(web, page, shot):
    web.open(page, "/app/search/search?" + urlencode({"q": "search " + SPL, "earliest": "rt-5m", "latest": "rt"}))
    _assert_shown_at_two_refreshes(page, UNFILLED)
    shot(page, "realtime-search-page")


def test_a_dashboard_panel_shows_no_added_rows_while_a_real_time_search_runs(open_view, page, shot, dashboard):
    open_view("search", dashboard("rt-5m", "rt"))
    _assert_shown_at_two_refreshes(page, UNFILLED)
    shot(page, "realtime-dashboard-panel")


def test_a_dashboard_panel_over_an_ordinary_range_shows_the_added_rows_at_each_refresh(
        open_view, page, shot, dashboard):
    """What the README advises in place of a real-time panel."""
    open_view("search", dashboard("-5m", "now", "<refresh>5s</refresh><refreshType>delay</refreshType>"))
    _assert_shown_at_two_refreshes(page, FILLED)
    shot(page, "refreshing-dashboard-panel")


def test_a_dashboard_panel_based_on_a_real_time_search_shows_no_added_rows_either(open_view, page, shot, dashboard):
    """The dashboard names the panel's search when it starts the base search, so splunkd treats it as part of that one.

    Asked for over REST without being named so, the same search is filled: only a browser shows what a person gets.
    """
    open_view("search", dashboard("rt-5m", "rt", based=True))
    _assert_shown_at_two_refreshes(page, UNFILLED)
    shot(page, "based-on-realtime-dashboard-panel")
