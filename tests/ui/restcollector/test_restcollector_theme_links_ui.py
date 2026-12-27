"""UI tests for a user on "system default", whose pages follow the operating system, and for the
theme carried on restcollector's own links (#393), in a real browser.

A Classic dashboard draws light unless the URL says ``?theme=``, and the app cannot act before
Splunk has painted its own page. So a dark system costs one reload, before any data is fetched,
and the links between the app's pages then carry the theme so that moving between them costs
none. These tests use a throwaway admin whose saved theme is written directly, never the owner's
own preference.
"""

import re

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.sandbox import read_user_prefs, write_user_prefs

from restcollector_ui_helpers import APP

INPUTS_ROOT = "#restcollector-inputs"
CONFIGURATION_ROOT = "#restcollector-configuration"
# view: (the app's root, what it shows once its data is drawn, the endpoint of that data)
PAGES = {
    "inputs": (INPUTS_ROOT, "%s table, %s .rc-empty" % (INPUTS_ROOT, INPUTS_ROOT),
               "/services/restcollector/collectors"),
    "configuration": (CONFIGURATION_ROOT,
                      ", ".join("%s #rc-panel-accounts %s" % (CONFIGURATION_ROOT, part)
                                for part in ("table", ".rc-empty")),
                      "/services/restcollector/accounts"),
}
# What user-prefs holds for someone who never chose a theme (observed on 10.6.1.1).
SYSTEM_DEFAULT = "default_system_theme"

_DARK_JS = """() => {
    const lin = (v) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
    const body = document.querySelector('.dashboard-body') || document.body;
    for (let n = body.parentNode; n && n.nodeType === 1; n = n.parentNode) {
        const m = /rgba?\\(\\s*([\\d.]+)[,\\s]+([\\d.]+)[,\\s]+([\\d.]+)(?:[,\\s/]+([\\d.]+%?))?/.exec(getComputedStyle(n).backgroundColor);
        if (m && !(m[4] !== undefined && parseFloat(m[4]) === 0)) {
            return 0.2126 * lin(m[1]) + 0.7152 * lin(m[2]) + 0.0722 * lin(m[3]) < 0.2;
        }
    }
    return false;
}"""


@pytest.fixture(params=["dark", "light"])
def system_page(request, sandbox, web):
    """A page signed in as a throwaway admin on "system default", in a browser whose operating
    system asks for the parameter."""
    name, password = sandbox.create_user(roles=["admin"], label="rcui_sys")
    write_user_prefs(sandbox.client, name, {"theme": SYSTEM_DEFAULT})
    assert (read_user_prefs(sandbox.client, name) or {}).get("theme") == SYSTEM_DEFAULT
    try:
        page = web.new_user_page(name, password)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    page.emulate_media(color_scheme=request.param)
    return request.param, page


def _watch(page):
    """Lists that fill with each document the tab asks for, and with each fetch of a page's data."""
    loads, data_gets = [], []
    endpoints = tuple(endpoint for _root, _ready, endpoint in PAGES.values())
    page.on("request", lambda req: loads.append(req.url)
            if req.is_navigation_request() and req.frame == page.main_frame else None)
    page.on("request", lambda req: data_gets.append(req.url.split("?")[0])
            if req.method == "GET" and req.url.split("?")[0].endswith(endpoints) else None)
    return loads, data_gets


def _wait_for_the_bar(page, wanted):
    """The app bar's two links change once the preference is read: a retrying wait, not one read."""
    links = ("() => Array.from(document.querySelectorAll('a[data-test=\"nav-item\"]'))"
             ".map((a) => a.getAttribute('href'))")
    try:
        page.wait_for_function(
            "(wanted) => { const h = (%s)(); return h.length >= 2 && h.every((x) => x.includes(wanted)); }" % links,
            arg=wanted, timeout=15000)
    except Exception:  # noqa: BLE001 - Playwright's TimeoutError; say what the links were
        pytest.fail("The app bar's links never all carried %s: %s (page %s)" % (wanted, page.evaluate(links), page.url))


def _assert_drawn(page, view, theme):
    """Splunk's page and the app's panel are both in ``theme``."""
    assert page.evaluate(_DARK_JS) == (theme == "dark")
    root = page.locator(PAGES[view][0])
    if theme == "dark":
        expect(root).to_have_class(re.compile(r"\brc-dark\b"))
    else:
        expect(root).not_to_have_class(re.compile(r"\brc-dark\b"))


def _open(web, page, view):
    try:
        return web.open_view(page, APP, view, ready_selector=PAGES[view][1])
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))


@pytest.mark.parametrize("view", sorted(PAGES))
def test_system_default_follows_the_operating_system(web, system_page, shot, view):
    theme, page = system_page
    loads, data_gets = _watch(page)
    _open(web, page, view)
    _wait_for_the_bar(page, "theme=" + theme)
    page.wait_for_timeout(1000)  # a late second load or fetch would land here
    # Splunk draws light without ?theme=, so only a dark system costs a reload, before the fetch.
    if theme == "dark":
        assert len(loads) == 2, loads
        assert "/app/restcollector/%s?theme=dark" % view in page.url, page.url
    else:
        assert len(loads) == 1, loads
        assert "theme=" not in page.url, page.url
    assert len(data_gets) == 1 and data_gets[0].endswith(PAGES[view][2]), data_gets
    _assert_drawn(page, view, theme)
    shot(page, "%s-system-default-%s" % (view, theme))


def test_system_default_moves_between_the_pages_in_one_load_each(web, system_page):
    theme, page = system_page
    other = "light" if theme == "dark" else "dark"
    loads, data_gets = _watch(page)
    _open(web, page, "inputs")
    _wait_for_the_bar(page, "theme=" + theme)
    title = page.locator('a[data-test="app-title"]')
    title.hover()
    # Not the bare app address: Splunk redirects that without the query.
    expect(title).to_have_attribute("href", re.compile(r"/app/restcollector/inputs\?theme=%s$" % theme))

    del loads[:], data_gets[:]
    page.locator('a[data-test="nav-item"][href*="/app/restcollector/configuration"]').click()
    page.wait_for_selector(PAGES["configuration"][1], state="visible")
    page.wait_for_timeout(1000)
    assert len(loads) == 1, loads
    assert loads[0].endswith("/configuration?theme=" + theme), loads
    assert len(data_gets) == 1 and data_gets[0].endswith(PAGES["configuration"][2]), data_gets
    _assert_drawn(page, "configuration", theme)

    # The operating system switches while the page is open: it stays, as it may hold unsaved
    # changes, and the next load takes the new setting although the address names the old one.
    del loads[:]
    page.emulate_media(color_scheme=other)
    page.wait_for_timeout(1500)
    assert loads == []
    _assert_drawn(page, "configuration", theme)
    page.reload()
    page.wait_for_url(re.compile(r"/configuration\?theme=%s#accounts$" % other))
    page.wait_for_selector(PAGES["configuration"][1], state="visible")
    page.wait_for_timeout(1000)
    assert len(loads) == 2, loads
    _assert_drawn(page, "configuration", other)


def test_system_default_keeps_the_add_form_and_its_account_link_carries_the_theme(web, system_page, shot):
    theme, page = system_page
    loads, _ = _watch(page)
    try:
        web.open(page, splk_ui.view_path(APP, "inputs") + "#add",
                 ready_selector=INPUTS_ROOT + " .rc-collector-form .rc-add-account")
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    # The form is drawn after the preference is read, so it is the page that is staying.
    page.wait_for_timeout(1000)
    assert len(loads) == (2 if theme == "dark" else 1), loads
    assert page.url.endswith("#add"), page.url
    _assert_drawn(page, "inputs", theme)
    link = page.locator(INPUTS_ROOT + " .rc-add-account")
    link.hover()
    expect(link).to_have_attribute("href", re.compile(r"/configuration\?theme=%s#accounts$" % theme))
    shot(page, "inputs-add-system-default-%s" % theme)
