"""UI tests for easyadmin's role management page, in a real browser.

The live tests prove the endpoint and the handler's writes; these prove what
only a browser shows: the page's JavaScript renders the grid, the tabs work,
and the page ends up in the signed-in user's theme. That last one was shipped
as working before anyone had seen it (see the docs-unobserved-claims lesson).

Read-only on purpose: nothing here saves a change, so the tests are safe to
run against any role set.
"""

import pytest

APP = "easyadmin"
VIEW = "role_management"
ROOT = "#easyadmin-roles"
# The grid exists only once the model has loaded and rendered.
READY = ROOT + " table.ea-table"
# The page's own endpoint, through Splunk Web's proxy (default/web.conf).
ENDPOINT = "/splunkd/__raw/services/easyadmin/roles?output_mode=json"


def _theme_preference(web, page):
    """The theme the page should be in for the signed-in user ("light", "dark" or None).

    Read inside the page, as the browser's own session, the way the page's
    script does it: current-context for the name, then that user's user-prefs.
    The rule is the page's: a saved light or dark, the browser's setting for
    "system default", and otherwise none.
    """
    stored = page.evaluate(
        """async () => {
            const get = async (url) => {
                const response = await fetch(url, {credentials: "same-origin",
                                                   headers: {"X-Requested-With": "XMLHttpRequest"}});
                if (!response.ok) { throw new Error("HTTP " + response.status + " from " + url); }
                return (await response.json()).entry[0].content;
            };
            const base = "/splunkd/__raw";
            const user = (await get(base + "/services/authentication/current-context?output_mode=json")).username;
            return (await get(base + "/servicesNS/" + encodeURIComponent(user)
                              + "/user-prefs/data/user-prefs/general?output_mode=json")).theme;
        }"""
    )
    if stored == "default_system_theme":
        dark = page.evaluate("() => window.matchMedia('(prefers-color-scheme: dark)').matches")
        return "dark" if dark else "light"
    return stored if stored in ("light", "dark") else None


def test_role_grid_renders(open_view, shot, page_log):
    """The page loads the role model and draws one row per role, including admin."""
    page = open_view(APP, VIEW, ready=READY)
    shot(page, "role_management")
    roles = [name.strip() for name in page.locator(ROOT + " th.ea-role .ea-role-name").all_inner_texts()]
    assert "admin" in roles
    # The same areas as Splunk Web's own role editor, and nothing more.
    labels = [t.strip() for t in page.locator(ROOT + " .ea-tab").all_inner_texts()]
    assert labels == ["Indexes", "Capabilities", "Inheritance", "Providers", "Restrictions",
                      "Resources"]
    assert page_log(page).page_errors == []


def test_switching_tabs_changes_the_active_tab(open_view):
    """Clicking another tab makes it the active one and redraws the grid."""
    page = open_view(APP, VIEW, ready=READY)
    tabs = page.locator(ROOT + " .ea-tab")
    second_label = tabs.nth(1).inner_text().strip()
    tabs.nth(1).click()
    active = page.locator(ROOT + " .ea-tab.ea-tab-active")
    assert active.count() == 1
    assert active.inner_text().strip() == second_label
    page.wait_for_selector(READY)


def test_page_follows_the_users_theme(web, open_view, shot):
    """With no ?theme=, the page ends up in the user's preferred theme.

    Classic dashboards ignore the preference on their own; the page reloads
    itself with ?theme=<preference> when Splunk drew the other one.
    """
    page = open_view(APP, VIEW, ready=READY)
    preference = _theme_preference(web, page)
    if preference not in ("light", "dark"):
        pytest.skip("signed-in user has no light/dark theme preference (got %r)" % preference)
    shot(page, "role_management-preference-%s" % preference)
    dark = "ea-dark" in (page.get_attribute(ROOT, "class") or "")
    assert dark == (preference == "dark")


def test_other_theme_in_url_is_corrected_once(web, open_view, shot):
    """Opened with the opposite ?theme=, the page reloads once into the preference."""
    page = open_view(APP, VIEW, ready=READY)
    preference = _theme_preference(web, page)
    if preference not in ("light", "dark"):
        pytest.skip("signed-in user has no light/dark theme preference (got %r)" % preference)
    other = "light" if preference == "dark" else "dark"
    page = open_view(APP, VIEW, theme=other, ready=READY)
    shot(page, "role_management-from-%s" % other)
    assert "theme=%s" % preference in page.url
    assert ("ea-dark" in (page.get_attribute(ROOT, "class") or "")) == (preference == "dark")


# Each page and the path of the model it fetches. The third item is the
# selector that exists only once that model has loaded and drawn.
MODEL_VIEWS = [
    ("role_management", "roles", "#easyadmin-roles table.ea-table"),
    ("user_management", "users", "#easyadmin-users table.ea-table"),
    ("app_management", "apps", "#easyadmin-apps .ea-grid"),
]


@pytest.mark.parametrize("view,name,ready", MODEL_VIEWS, ids=[v[0] for v in MODEL_VIEWS])
def test_opened_in_the_other_theme_the_model_is_fetched_once(web, open_view, view, name, ready):
    """The page decides its theme before it loads data, so the data loads once.

    It used to fetch the whole model, find out from it that Splunk drew the
    other theme, reload, and fetch the model again: slow on a big instance.
    """
    page = open_view(APP, VIEW, ready=READY)
    preference = _theme_preference(web, page)
    if preference not in ("light", "dark"):
        pytest.skip("signed-in user has no light/dark theme preference (got %r)" % preference)
    other = "light" if preference == "dark" else "dark"

    # Only the page's own model, not Splunk's servicesNS/.../easyadmin/apps/local
    # and not the apps page's separate /conf request.
    suffix = "/services/easyadmin/" + name
    fetched = []

    def on_request(request):
        if request.method == "GET" and request.url.split("?")[0].endswith(suffix):
            fetched.append((request.url, request.frame.url))

    page.on("request", on_request)
    try:
        page = open_view(APP, view, theme=other, ready=ready)
        page.wait_for_timeout(1000)  # a late second request would land here
    finally:
        page.remove_listener("request", on_request)
    assert "theme=%s" % preference in page.url
    assert len(fetched) == 1, "model fetched %d times: %r" % (len(fetched), fetched)
    assert "theme=%s" % preference in fetched[0][1], "fetched while still in the other theme"


def test_page_loads_when_the_theme_preference_cannot_be_read(open_view, page, page_log):
    """A failed preference request is not an error: the page still loads its data."""
    page.route("**/user-prefs/data/user-prefs/general*", lambda route: route.abort())
    page = open_view(APP, VIEW, ready=READY)
    assert page.locator(READY).count() == 1
    assert page_log(page).page_errors == []


# Item 166: with easyadmin_common.js missing nothing reloads the page into the saved theme,
# so ?theme= decides what Splunk draws and both palettes are checked in a real browser.
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_shared_script_that_does_not_load_is_reported_not_left_loading(
        open_view, page, shot, alert_follows_theme, theme):
    """Item 155: the page needs easyadmin_common.js. If it does not arrive (an interrupted
    download, a Splunk Web that ran the page script first), the panel says so and what to do,
    instead of "Loading roles..." for ever. Both of the file's URLs are refused: the script=
    one and the path RequireJS falls back to."""
    page.route("**/easyadmin_common.js*", lambda route: route.abort())
    page = open_view(APP, VIEW, theme=theme, ready=ROOT + " .ea-message.ea-error")
    shot(page, "role_management-shared-script-missing-%s" % theme)
    alert = page.locator(ROOT + ' .ea-message.ea-error[role="alert"]')
    assert alert.count() == 1
    text = alert.inner_text()
    assert '"easyadmin_common"' in text
    assert "Reload the page" in text
    # Item 166: the alert is in the palette of the theme Splunk drew (dark under dark).
    assert alert_follows_theme(page, ROOT, ROOT + " .ea-message.ea-error") == theme
    assert "Loading roles" not in page.locator(ROOT).inner_text()
