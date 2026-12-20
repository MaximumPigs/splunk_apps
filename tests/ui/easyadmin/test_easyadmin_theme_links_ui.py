"""UI tests for the theme carried on easyadmin's own links (#234), in a real browser.

A Classic dashboard draws light unless the URL says ``?theme=``, and Splunk adds this app's files
about 1.4 s after it has painted its own page, so the app cannot hide that first frame. What it can
do is keep the theme in the URL of every link to one of its own pages, so moving between pages needs
no reload. These tests use a throwaway admin whose saved theme is written directly, never the
owner's own preference.
"""

import re

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.sandbox import write_user_prefs

APP = "easyadmin"
ROLES = "role_management"
ROLES_ROOT = "#easyadmin-roles"
USERS_ROOT = "#easyadmin-users"
ROLES_READY = ROLES_ROOT + " table.ea-table"
USERS_READY = USERS_ROOT + " table.ea-table"
USERS_MODEL = "/services/easyadmin/users"

# Every link to one of the app's pages that is not drawn by the page itself: Splunk's app bar and
# app icon. Their hrefs, as the browser resolves them.
_BAR_HREFS_JS = """() => Array.from(document.querySelectorAll('a[href]'))
    .filter((a) => !a.closest('#easyadmin-roles'))
    .map((a) => new URL(a.getAttribute('href'), location.href))
    .filter((u) => /\\/app\\/easyadmin(\\/|$)/.test(u.pathname))
    .map((u) => u.pathname + u.search)"""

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
def themed_page(request, sandbox, web):
    """A page signed in as a throwaway admin whose saved theme is the parameter."""
    name, password = sandbox.create_user(roles=["admin"], label="easyadmin_tlui")
    write_user_prefs(sandbox.client, name, {"theme": request.param})
    try:
        return request.param, web.new_user_page(name, password)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)


def _open(web, page, view, ready, **kwargs):
    try:
        return web.open_view(page, APP, view, ready_selector=ready, **kwargs)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))


def test_the_apps_links_carry_the_theme_and_a_click_loads_the_next_page_once(web, themed_page, shot):
    theme, page = themed_page
    _open(web, page, ROLES, ROLES_READY)
    wanted = "theme=" + theme
    # The app bar's five links change once the preference is read: a retrying wait, not one read.
    try:
        page.wait_for_function(
            "(wanted) => { const h = Array.from(document.querySelectorAll('a[data-test=\"nav-item\"]'))"
            ".map((a) => a.getAttribute('href')); return h.length >= 5 && h.every((x) => x.includes(wanted)); }",
            arg=wanted, timeout=15000)
    except Exception:  # noqa: BLE001 - Playwright's TimeoutError; say what the links were
        pytest.fail("The app bar's links never all carried %s: %s (page %s)"
                    % (wanted, page.evaluate(_BAR_HREFS_JS), page.url))
    # Splunk may redraw a link (the app title was seen with its own href again after the page
    # settled); the page puts the theme back when the link is used, which is what matters.
    title = page.locator('a[data-test="app-title"]')
    title.hover()
    # Not the bare app address: Splunk answers that with a 303 that drops the query.
    expect(title).to_have_attribute("href", re.compile(r"/app/easyadmin/%s\?%s$" % (ROLES, wanted)))

    navigations, model_gets = [], []
    page.on("framenavigated", lambda frame: navigations.append(frame.url) if frame == page.main_frame else None)
    page.on("request", lambda req: model_gets.append(req.url)
            if USERS_MODEL in req.url and req.method == "GET" else None)
    page.locator('a[href*="/app/easyadmin/user_management"]:not(#easyadmin-roles a)').first.click()
    page.wait_for_selector(USERS_READY, state="visible")

    assert len(navigations) == 1, navigations
    assert re.search(r"/user_management\?theme=%s$" % theme, navigations[0]), navigations
    assert len(model_gets) == 1, model_gets
    assert page.evaluate(_DARK_JS) == (theme == "dark")
    if theme == "dark":
        expect(page.locator(USERS_ROOT)).to_have_class(re.compile(r"\bea-dark\b"))
    else:
        expect(page.locator(USERS_ROOT)).not_to_have_class(re.compile(r"\bea-dark\b"))
    shot(page, "user_management-moved-to-in-%s" % theme)


def test_the_users_link_in_a_role_carries_the_theme_when_it_is_used(web, sandbox, themed_page):
    theme, page = themed_page
    role = sandbox.create_role(label="easyadmin_tlr", imported_roles="user")
    sandbox.create_user(roles=[role], label="easyadmin_tlu")
    _open(web, page, ROLES, ROLES_READY)
    link = page.locator('%s th.ea-role:has(.ea-role-name:text-is("%s")) .ea-role-users' % (ROLES_ROOT, role))
    expect(link).to_have_text("1 user")
    link.hover()
    expect(link).to_have_attribute("href", re.compile(r"role=%s&theme=%s$" % (re.escape(role), theme)))
