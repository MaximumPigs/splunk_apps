"""UI tests for the Configuration precedence tab of easyadmin's App management page.

A macro with the same name but different definitions is created in the search
and launcher apps (each in its app's local/macros.conf) and deleted after the
test; the tab must show the clash in btool's global order.
"""

import re
import time
import urllib.parse

import pytest
from playwright.sync_api import expect

from splk.rest import SplunkError
from easyadmin_panel_sections import expand_panel_sections

from test_easyadmin_apps_ui import _filter, _object, _open, knowledge, macro  # noqa: F401

APP = "easyadmin"
VIEW = "app_management"
ROOT = "#easyadmin-apps"
READY = ROOT + " .ea-grid"
STANZAS = ROOT + " .ea-stanzas, " + ROOT + " .ea-conf .ea-empty"


def q(name):
    return urllib.parse.quote(name, safe="")


@pytest.fixture
def clashing_macro(sandbox_client):
    name = "easyadmin_ui_conf_%d" % int(time.time() * 1000)
    made = []
    try:
        for app, definition in (("search", "index=_internal"), ("launcher", "index=_audit")):
            sandbox_client.request("POST", "/servicesNS/nobody/%s/admin/macros" % app,
                                   {"name": name, "definition": definition})
            made.append(app)
        yield name
    finally:
        for app in made:
            try:
                sandbox_client.request("DELETE", "/servicesNS/nobody/%s/admin/macros/%s" % (app, q(name)))
            except SplunkError:
                pass


def _open_tab(open_view, conf="macros"):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + ' button[data-fid="tab:conf"]').click()
    page.wait_for_selector(STANZAS)
    if conf:
        page.locator(ROOT + " .ea-conf-file").select_option(conf)
        page.locator(ROOT + " .ea-busy").wait_for(state="detached")
        page.wait_for_selector(STANZAS)
    return page


def test_tab_shows_a_clash_in_precedence_order(open_view, clashing_macro, shot, page_log):
    """The precedence tab lists a stanza set differently in two apps, the value in effect first."""
    page = _open_tab(open_view)
    tab = page.locator(ROOT + ' button[data-fid="tab:conf"]')
    assert tab.get_attribute("aria-selected") == "true"
    page.locator(ROOT + " .ea-conf-filter").fill(clashing_macro)
    stanza = page.locator(ROOT + ' .ea-stanza:has(.ea-stanza-name:text-is("[%s]"))' % clashing_macro)
    assert stanza.count() == 1
    assert "1 conflicting setting" in stanza.locator("summary").inner_text()
    stanza.locator("summary").click()
    row = stanza.locator('tr:has(.ea-prec-name code:text-is("definition"))')
    assert "values differ" in row.inner_text()
    sources = row.locator(".ea-prec-sources li").all_inner_texts()
    # macros.conf is read at search time, per app: the page says so and does
    # not claim the first value is the one in effect everywhere.
    assert sources[0].startswith("first in global order")
    assert "launcher / local" in sources[0] and "index=_audit" in sources[0]
    assert sources[1].startswith("later in global order") and "search / local" in sources[1]
    assert "read at search time, per app" in page.locator(ROOT + " .ea-prec-searchtime").inner_text()
    # Nothing is styled as winning or struck through: per app, either may apply.
    decorations = row.locator(".ea-prec-value").evaluate_all(
        "nodes => nodes.map(n => getComputedStyle(n).textDecorationLine)")
    assert "line-through" not in decorations
    assert row.locator(".ea-prec-effective, .ea-prec-overridden").count() == 0
    shot(page, "app_management_precedence")
    assert page_log(page).page_errors == []


def test_app_filter_keeps_stanzas_that_app_sets(open_view, clashing_macro):
    """"Only stanzas set by app" keeps the stanzas that app sets something in."""
    page = _open_tab(open_view)
    page.locator(ROOT + " .ea-conf-app").select_option("launcher")
    names = [n.strip("[]") for n in page.locator(ROOT + " .ea-stanza-name").all_inner_texts()]
    assert clashing_macro in names


def test_the_toolbar_stays_on_one_row_with_props_at_1440(open_view, shot):
    """With props.conf chosen the app menu is capped at 200px, so Reload stays on the file menu's row.

    The menu used to grow to its longest option, which pushed Reload under the other controls. A
    cut-short name shows in full as the menu's title.
    """
    page = open_view(APP, VIEW, ready=READY)
    page.set_viewport_size({"width": 1440, "height": 1200})
    page.locator(ROOT + ' button[data-fid="tab:conf"]').click()
    page.wait_for_selector(STANZAS)
    page.locator(ROOT + " .ea-conf-file").select_option("props")
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")
    page.wait_for_selector(STANZAS)
    app_menu = page.locator(ROOT + " .ea-conf-app")
    # The first named app: the longest name decides how wide the menu would grow.
    names = [t for t in app_menu.locator("option").all_inner_texts() if t != "Any app"]
    assert names
    app_menu.select_option(label=max(names, key=len))
    shot(page, "conf_toolbar_props_1440")
    file_box = page.locator(ROOT + " .ea-conf-file").bounding_box()
    app_box = app_menu.bounding_box()
    reload_box = page.locator(ROOT + ' button[data-fid="conf-reload"]').bounding_box()
    assert app_box["width"] <= 200
    assert abs(reload_box["y"] - file_box["y"]) < file_box["height"] / 2
    assert app_menu.get_attribute("title") == max(names, key=len)


def test_stanzas_without_conflicts_are_listed_on_request(open_view, clashing_macro, sandbox_client):
    """Without a clash the stanza is hidden until "Include stanzas without conflicts" is ticked."""
    sandbox_client.request("DELETE", "/servicesNS/nobody/launcher/admin/macros/%s" % q(clashing_macro))
    page = _open_tab(open_view)
    page.locator(ROOT + " .ea-conf-filter").fill(clashing_macro)
    assert page.locator(ROOT + " .ea-stanza").count() == 0
    # Either other stanzas still clash ("No stanzas match the filters.") or
    # none do ("No conflicts: ..."); both say why the list is empty.
    text = page.locator(ROOT + " .ea-conf").inner_text()
    assert "No stanzas match the filters." in text or "No conflicts:" in text
    page.locator(ROOT + ' input[data-fid="conf-all"]').check()
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")
    page.wait_for_selector(ROOT + " .ea-stanza")
    assert page.locator(ROOT + " .ea-stanza").count() == 1


def test_secret_values_show_as_hidden(open_view):
    """Passwords and keys are listed as set but their values are never shown."""
    page = _open_tab(open_view, conf="server")
    page.locator(ROOT + ' input[data-fid="conf-all"]').check()
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")
    page.wait_for_selector(ROOT + " .ea-stanza")
    # pass4SymmKey is set in etc/system on every instance ([general]).
    page.locator(ROOT + " .ea-conf-filter").fill("general")
    stanza = page.locator(ROOT + ' .ea-stanza:has(.ea-stanza-name:text-is("[general]"))')
    stanza.locator("summary").click()
    more = stanza.locator(".ea-prec-more")
    if more.count():
        more.click()
    # Exact name: has_text would also match pass4SymmKey_minLength and the like.
    row = stanza.locator('tr:has(.ea-prec-name code:text-is("pass4SymmKey"))')
    assert "secret, hidden" in row.inner_text()
    # server.conf is not a search-time file: its first value is in effect,
    # and any later ones are struck through as overridden.
    assert row.locator(".ea-prec-sources li").first.inner_text().startswith("in effect")
    later = row.locator(".ea-prec-overridden .ea-prec-value")
    if later.count():
        assert later.first.evaluate("n => getComputedStyle(n).textDecorationLine") == "line-through"
    assert page.locator(ROOT + " .ea-prec-searchtime").count() == 0
    assert set(v.strip() for v in row.locator(".ea-prec-value").all_inner_texts()) <= {"********", "(empty)"}


def test_precedence_link_opens_the_tab(web, page):
    """#precedence in the address opens the precedence tab straight away, so the view can be linked."""
    page.goto(web.url("/app/%s/%s#precedence" % (APP, VIEW)), wait_until="load")
    page.wait_for_selector(STANZAS, timeout=60000)
    assert page.locator(ROOT + ' button[data-fid="tab:conf"]').get_attribute("aria-selected") == "true"


def test_tabs_follow_the_arrow_keys(open_view):
    """Left and Right move between the tabs; only the active tab is in the Tab order."""
    page = open_view(APP, VIEW, ready=READY)
    apps_tab = page.locator(ROOT + ' button[data-fid="tab:apps"]')
    assert apps_tab.get_attribute("tabindex") == "0"
    assert page.locator(ROOT + ' button[data-fid="tab:conf"]').get_attribute("tabindex") == "-1"
    apps_tab.focus()
    page.keyboard.press("ArrowRight")
    conf_tab = page.locator(ROOT + ' button[data-fid="tab:conf"]')
    assert conf_tab.get_attribute("aria-selected") == "true"
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "tab:conf"
    assert page.locator(ROOT + " #ea-tabpanel").get_attribute("aria-labelledby") == "ea-tab-conf"


# ----------------------------------------------- from an object's details panel

LINK = ROOT + ' .ea-panel button[data-fid="panel-precedence"]'
TAB = ROOT + ' button[data-fid="tab:conf"]'
LIVE = ROOT + ' > .ea-sr-only[role="status"]'


def _stanza(page, name):
    return page.locator(ROOT + ' .ea-stanza:has(.ea-stanza-name:text-is("[%s]"))' % name)


def _open_object_panel(page, name, app="search"):
    _filter(page, name)
    _object(page, app, name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + " .ea-panel .ea-settings").first.wait_for()


def _settled(page):
    """Wait until the tab has stopped reading."""
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")


def test_details_panel_opens_the_objects_stanza_in_precedence(open_view, macro, shot, page_log):
    """The panel's link lands on the object's own file and stanza, listed first, open, with every
    setting shown, whatever the tab was last left on."""
    name = macro()
    page = _open(open_view)
    # Leave the tab on another file, an app filter and a filter that would hide the stanza.
    page.locator(TAB).click()
    page.wait_for_selector(STANZAS)
    page.locator(ROOT + " .ea-conf-file").select_option("props")
    _settled(page)
    page.locator(ROOT + " .ea-conf-app").select_option("launcher")
    page.locator(ROOT + " .ea-conf-filter").fill("zzz")
    page.locator(ROOT + ' button[data-fid="tab:apps"]').click()
    _open_object_panel(page, name)
    link = page.locator(LINK)
    assert link.inner_text() == "Show in Configuration precedence"
    page.set_viewport_size({"width": 1440, "height": 1500})   # the link is below a short window's fold
    shot(page, "app_management_precedence_link")
    link.click()
    _settled(page)
    page.wait_for_selector(ROOT + " .ea-stanza")

    assert page.locator(TAB).get_attribute("aria-selected") == "true"
    assert page.evaluate("() => window.location.hash") == "#precedence"
    assert page.locator(ROOT + " .ea-panel").count() == 0
    assert page.locator(ROOT + " .ea-conf-file").input_value() == "macros"
    assert page.locator(ROOT + " .ea-conf-filter").input_value() == name
    assert page.locator(ROOT + " .ea-conf-app").input_value() == ""
    assert page.locator(ROOT + ' input[data-fid="conf-all"]').is_checked()
    first = page.locator(ROOT + " .ea-stanza").first
    assert first.locator(".ea-stanza-name").inner_text() == "[%s]" % name
    assert first.evaluate("n => n.open")
    expect(first.locator('tr:has(.ea-prec-name code:text-is("definition"))')).to_be_visible()
    assert page.evaluate("() => document.activeElement.getAttribute('data-fid')") == "stanza:" + name
    shot(page, "app_management_precedence_from_panel")
    assert page_log(page).page_errors == []


def test_the_objects_stanza_is_listed_first_among_longer_names(open_view, macro, sandbox_client):
    """A longer name containing this one sorts first by name; the object's own stanza still leads."""
    name = macro()
    longer = "a_" + name
    sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros",
                           {"name": longer, "definition": "index=_audit"})
    try:
        page = _open(open_view)
        _open_object_panel(page, name)
        page.locator(LINK).click()
        _settled(page)
        page.wait_for_selector(ROOT + " .ea-stanza")
        names = page.locator(ROOT + " .ea-stanza-name").all_inner_texts()
        assert names == ["[%s]" % name, "[%s]" % longer]
        # Typing in the filter ends the link's order: both still match, now in name order.
        page.locator(ROOT + " .ea-conf-filter").fill(name[1:])
        names = page.locator(ROOT + " .ea-stanza-name").all_inner_texts()
        assert names == ["[%s]" % longer, "[%s]" % name]
    finally:
        sandbox_client.request("DELETE", "/servicesNS/nobody/search/admin/macros/%s" % q(longer))


def test_unsaved_typing_in_the_panel_is_asked_about_before_leaving(open_view, macro):
    """The panel closes for the link, so typing that is not staged is asked about first."""
    name = macro()
    page = _open(open_view)
    _open_object_panel(page, name)
    panel = page.locator(ROOT + " .ea-panel")
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit")
    asked = []

    def decline(dialog):
        asked.append(dialog.message)
        dialog.dismiss()
    page.once("dialog", decline)
    page.locator(LINK).click()
    assert len(asked) == 1 and "your edit to the setting" in asked[0]
    assert page.locator(TAB).get_attribute("aria-selected") == "false"
    assert page.locator("#ea-edit-value").input_value() == "index=_audit"

    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(LINK).click()
    page.wait_for_selector(ROOT + " .ea-stanza")
    assert page.locator(TAB).get_attribute("aria-selected") == "true"


def test_the_precedence_tab_hides_the_panel_and_apps_brings_it_back(open_view, macro, shot, page_log):
    """The panel is fixed over the page, so it must not stay over the precedence tab; switching tab
    hides it without asking, and Apps shows it again with the unstaged typing in it."""
    name = macro()
    page = _open(open_view)
    _open_object_panel(page, name)
    panel = page.locator(ROOT + " .ea-panel")
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))

    page.locator(TAB).click()
    expect(page.locator(TAB)).to_have_attribute("aria-selected", "true")
    page.wait_for_selector(STANZAS)   # the screenshot shows the tab drawn, not its loading state
    expect(page.locator(ROOT + " .ea-panel")).to_have_count(0)
    expect(page.locator(ROOT)).not_to_have_class(re.compile(r"\bea-panel-open\b"))
    shot(page, "app_management_precedence_panel_hidden")
    page.keyboard.press("Escape")   # leaves the hidden panel alone

    page.locator(ROOT + ' button[data-fid="tab:apps"]').click()
    expect(page.locator(ROOT + " .ea-panel")).to_be_visible()
    expect(page.locator(ROOT)).to_have_class(re.compile(r"\bea-panel-open\b"))
    expect(page.locator("#ea-edit-value")).to_have_value("index=_audit")
    assert asked == []
    assert page_log(page).page_errors == []


def test_staged_changes_survive_the_link(open_view, macro):
    """Following the link leaves the Apps tab's staged changes as they are."""
    name = macro()
    page = _open(open_view)
    _open_object_panel(page, name)
    panel = page.locator(ROOT + " .ea-panel")
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit")
    panel.locator('button[data-fid="setting-stage:definition"]').click()
    page.locator(LINK).click()
    page.wait_for_selector(ROOT + " .ea-stanza")
    assert page.locator(ROOT + " .ea-tab-count").inner_text() == "1"
    page.locator(ROOT + ' button[data-fid="tab:apps"]').click()
    assert "settings changed (1)" in _object(page, "search", name).inner_text()


def test_no_precedence_link_for_private_or_props_based_objects(open_view, macro, knowledge, sandbox_client):
    """No link where the tab could not show the stanza: a private object (the tab does not read
    etc/users) and a props-based one (one line of a shared stanza). Absence of a new control, so
    it cannot fail before the change; the other tests prove the link exists."""
    stamp = int(time.time() * 1000)
    stanza = "easyadmin_ui_st_%d" % stamp
    cls = "easyadmin_ui_%d" % stamp
    extraction = "%s : EXTRACT-%s" % (stanza, cls)
    knowledge("data/props/extractions", {"name": cls, "stanza": stanza, "type": "EXTRACT",
                                         "value": r"pq=(?<pq>\d+)"}, extraction)
    user = sandbox_client.request("GET", "/services/authentication/current-context")["entry"][0]["content"]["username"]
    private = "easyadmin_ui_private_%d" % stamp
    path = "/servicesNS/%s/search/admin/macros" % q(user)
    sandbox_client.request("POST", path, {"name": private, "definition": "index=_internal"})
    try:
        page = _open(open_view)
        _filter(page, cls)
        _object(page, "search", extraction).locator(".ea-object-name").click()
        expand_panel_sections(page)
        page.locator(ROOT + " .ea-panel .ea-settings").first.wait_for()
        assert page.locator(ROOT + " .ea-panel .ea-settings").inner_text()
        assert page.locator(LINK).count() == 0
        page.keyboard.press("Escape")
        _filter(page, private)
        _object(page, "search", private).locator(".ea-object-name").click()
        expand_panel_sections(page)
        page.locator(ROOT + " .ea-panel .ea-settings").first.wait_for()
        assert "private" in page.locator(ROOT + " .ea-panel").inner_text().lower()
        assert page.locator(LINK).count() == 0
    finally:
        sandbox_client.request("DELETE", "%s/%s" % (path, q(private)))


def test_a_missing_conf_file_is_said_not_swapped(open_view, macro):
    """When the file is not in the tab's list the tab says so rather than showing another file."""
    name = macro()
    page = _open(open_view)
    requests = []

    def route(r):
        url = r.request.url
        requests.append(url)
        if "conf=" in url:
            r.continue_()
            return
        response = r.fetch()
        body = response.json()
        body["confs"] = [c for c in body["confs"] if c != "macros"]
        r.fulfill(response=response, json=body)
    page.route("**/services/easyadmin/conf?**", route)
    _open_object_panel(page, name)
    page.locator(LINK).click()
    # Not any .ea-info: the busy line "Reading ..." is one too, and is there first.
    page.wait_for_selector(ROOT + " .ea-conf .ea-prec-missing")
    text = page.locator(ROOT + " .ea-conf").inner_text()
    said = ("macros.conf was not found in any app or in etc/system, so the stanza [%s] cannot be shown. "
            "Choose a file above, or Reload to look again." % name)
    assert said in text
    assert page.locator(LIVE).text_content() == said
    assert page.locator(ROOT + " .ea-stanza").count() == 0
    assert not [u for u in requests if "conf=" in u]
    # Choosing a file ends it: the message and the empty choice go, and that file is read.
    file_select = page.locator(ROOT + " .ea-conf-file")
    assert file_select.input_value() == ""
    file_select.select_option("props")
    _settled(page)
    # The filter still holds the macro's name, so props.conf is read but lists nothing.
    assert " in props.conf " in page.locator(ROOT + " .ea-conf .ea-summary").inner_text()
    assert page.locator(ROOT + " .ea-prec-missing").count() == 0
    assert file_select.locator('option[value=""]').count() == 0
    assert [u for u in requests if "conf=props" in u]


def test_reload_after_a_missing_file_looks_for_that_file_again(open_view, macro):
    """The missing-file message says "Reload to look again": once the file is there, Reload lands on the
    object's own file and stanza, not on whichever file is first in the list."""
    name = macro()
    page = _open(open_view)
    hide = [True]

    def route(r):
        if "conf=" in r.request.url or not hide[0]:
            r.continue_()
            return
        response = r.fetch()
        body = response.json()
        body["confs"] = [c for c in body["confs"] if c != "macros"]
        r.fulfill(response=response, json=body)
    page.route("**/services/easyadmin/conf?**", route)
    _open_object_panel(page, name)
    page.locator(LINK).click()
    page.wait_for_selector(ROOT + " .ea-conf .ea-prec-missing")
    hide[0] = False   # the file has appeared since
    page.locator(ROOT + ' button[data-fid="conf-reload"]').click()
    _settled(page)
    page.wait_for_selector(ROOT + " .ea-stanza")
    assert page.locator(ROOT + " .ea-conf-file").input_value() == "macros"
    assert page.locator(ROOT + " .ea-prec-missing").count() == 0
    first = page.locator(ROOT + " .ea-stanza").first
    assert first.locator(".ea-stanza-name").inner_text() == "[%s]" % name
    assert first.evaluate("n => n.open")
    assert page.evaluate("() => document.activeElement.getAttribute('data-fid')") == "stanza:" + name


def test_a_vanished_stanza_is_said(open_view, macro, sandbox_client):
    """The object was removed outside the page since the panel loaded: the tab says its stanza is absent."""
    name = macro()
    page = _open(open_view)
    _open_object_panel(page, name)
    sandbox_client.request("DELETE", "/servicesNS/nobody/search/admin/macros/%s" % q(name))
    page.locator(LINK).click()
    _settled(page)
    absent = page.locator(ROOT + " .ea-prec-absent")
    said = "No app or etc/system sets a [%s] stanza in macros.conf." % name
    assert absent.inner_text() == said
    assert page.locator(LIVE).text_content().startswith(said + " ")
    page.locator(ROOT + " .ea-conf-filter").fill(name[:-1])
    assert absent.count() == 0
    assert said not in page.locator(LIVE).text_content()


def test_an_overtaken_precedence_answer_is_ignored(open_view):
    """Only the latest request may change the tab: a slow answer to an earlier one, arriving after
    the newer one has drawn, must not replace it. The earlier answer here is made up, so a stanza
    from it showing at all is the failure."""
    page = _open(open_view, builtin=False)
    page.locator(TAB).click()
    page.wait_for_selector(STANZAS)
    held = []

    def hold(r):
        url = r.request.url
        if "conf=props" in url and "all=1" not in url and not held:
            held.append(r)   # answered below, after the newer request has drawn
            return
        r.continue_()
    page.route("**/services/easyadmin/conf?**", hold)
    page.locator(ROOT + " .ea-conf-file").select_option("props")
    page.locator(ROOT + " .ea-busy").wait_for()
    assert held, "the first props request was not held"
    # The box stays usable while reading; ticking it sends a second, newer request.
    page.locator(ROOT + ' input[data-fid="conf-all"]').check()
    _settled(page)
    page.wait_for_selector(ROOT + " .ea-stanza")
    stale = {"conf": "props", "search_time": True, "order": [{"app": "search", "layer": "local"}],
             "stanzas": [{"name": "easyadmin_ui_stale_answer", "conflicts": 1, "apps": ["search"],
                          "settings": []}],
             "conflicting_stanzas": 1}
    held_url = held[0].request.url
    with page.expect_response(lambda response: response.url == held_url):
        held[0].fulfill(json=stale)
    page.wait_for_timeout(300)   # the page's handlers for that answer have run
    assert page.locator(ROOT + ' .ea-stanza-name:text-is("[easyadmin_ui_stale_answer]")').count() == 0
    assert page.locator(ROOT + " .ea-stanza").count() > 1
    assert page.locator(ROOT + ' input[data-fid="conf-all"]').is_checked()
    assert page.locator(ROOT + " .ea-busy").count() == 0
