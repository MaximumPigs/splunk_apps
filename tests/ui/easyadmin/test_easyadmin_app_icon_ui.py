"""UI tests for easyadmin's app icon (item 179), in a real browser.

Splunk Web draws the app's own icon in the sidebar of every easyadmin page and in the launcher's
app list; without ``static/appIcon.png`` it draws a placeholder instead. These tests read the
``<img>`` Splunk drew, check the browser decoded it at the packaged size, and take the pictures
the owner approves the look from. Read-only: nothing is saved.
"""

from pathlib import Path

import pytest

from splk import ui as splk_ui
from splk.sandbox import write_user_prefs

STATIC = Path(__file__).resolve().parents[3] / "apps" / "easyadmin" / "static"

APP = "easyadmin"
READY = "#easyadmin-roles table.ea-table"

# Every <img> on the page that comes from this app's static folder: what Splunk drew for the app.
ICONS = """() => Array.from(document.querySelectorAll('img'))
    .filter(i => /\\/easyadmin\\/static\\/appIcon/.test(i.src))
    .map(i => ({src: i.src, width: i.naturalWidth, height: i.naturalHeight, done: i.complete,
                shown: i.getBoundingClientRect().width > 0}))"""


# The bytes the browser received for an image's address. Splunk answers 200 with its own placeholder
# for an app with no icon, and that is also 36x36, so size and status cannot tell the two apart.
BYTES = """async (src) => Array.from(new Uint8Array(await (await fetch(src)).arrayBuffer()))"""


def _is_packaged_icon(page, icon):
    """True when the image Splunk drew is the packaged file for its size, byte for byte."""
    name = icon["src"].rsplit("/", 1)[1]
    return bytes(page.evaluate(BYTES, icon["src"])) == (STATIC / name).read_bytes()


def _icons(page):
    # The sidebar and launcher render after the load event, so poll for the image.
    page.wait_for_function("(js) => (%s)().length > 0" % ICONS.strip(), timeout=15000)
    return page.evaluate(ICONS)


def test_sidebar_draws_the_app_icon(open_view, shot, page_log):
    """The sidebar of an easyadmin page shows the packaged 36x36 icon, not the placeholder."""
    page = open_view(APP, "role_management", ready=READY, settle_ms=1000)
    icons = _icons(page)
    shot(page, "app_icon_sidebar")
    assert icons, "the sidebar drew no icon from the app's static folder"
    icon = icons[0]
    assert icon["done"] and icon["shown"]
    assert (icon["width"], icon["height"]) == (36, 36)
    assert _is_packaged_icon(page, icon), "the sidebar drew Splunk's placeholder, not easyadmin's icon"
    assert page_log(page).page_errors == []


def test_launcher_lists_the_app_with_its_icon(open_view, shot):
    """The launcher's app list shows easyadmin with the packaged icon."""
    page = open_view("launcher", "home", settle_ms=2000)
    icons = _icons(page)
    shot(page, "app_icon_launcher")
    assert icons, "the launcher drew no easyadmin icon"
    assert all((i["width"], i["height"]) == (36, 36) and i["done"] for i in icons)
    assert all(_is_packaged_icon(page, i) for i in icons), "the launcher drew Splunk's placeholder"


# True when the shell behind the app bar is dark: the first opaque background up from the body
# (relative luminance below 0.2, the same rule the UX audit uses to tell which theme was drawn).
_DARK_JS = """() => {
    const lin = (v) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
    const body = document.querySelector('.dashboard-body') || document.body;
    for (let n = body; n && n.nodeType === 1; n = n.parentNode) {
        const m = /rgba?\\(\\s*([\\d.]+)[,\\s]+([\\d.]+)[,\\s]+([\\d.]+)(?:[,\\s/]+([\\d.]+%?))?/.exec(getComputedStyle(n).backgroundColor);
        if (m && !(m[4] !== undefined && parseFloat(m[4]) === 0)) {
            return 0.2126 * lin(m[1]) + 0.7152 * lin(m[2]) + 0.0722 * lin(m[3]) < 0.2;
        }
    }
    return false;
}"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_icon_is_drawn_in_both_themes(sandbox, web, shot, theme):
    """The sidebar, the Apps menu and the launcher draw the packaged icons in both themes.

    Splunk's shell and easyadmin's pages follow the signed-in user's saved theme and ignore
    ``?theme=``, so the theme is set on a throwaway admin's preferences and the page is checked
    to be in it; otherwise both cases would draw the owner's saved theme. The shots are what the
    owner approves the look from.
    """
    name, password = sandbox.create_user(roles=["admin"], label="easyadmin_iconui_theme")
    # Written directly: the user is deleted at the end, so there is nothing to put back.
    write_user_prefs(sandbox.client, name, {"theme": theme})
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, "role_management", ready_selector=READY, settle_ms=1000)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    assert page.evaluate(_DARK_JS) == (theme == "dark"), "the page was not drawn in the %s theme" % theme
    icons = _icons(page)
    shot(page, "app_icon_sidebar_%s" % theme)
    assert icons and (icons[0]["width"], icons[0]["height"]) == (36, 36)
    assert _is_packaged_icon(page, icons[0]), "the %s sidebar drew Splunk's placeholder" % theme

    # Splunk draws the Alt file (a light mark on a dark tile) in the Splunk bar's Apps menu in
    # both themes, though that menu is white in the light theme; the dark tile is what keeps it
    # readable there. The sidebar and the launcher draw appIcon.png in both.
    page.locator('[data-test="apps-dropdown"]').first.click()
    page.wait_for_function("(js) => (%s)().some(i => /appIconAlt\\.png$/.test(i.src))" % ICONS.strip(),
                           timeout=15000)
    alt = [i for i in page.evaluate(ICONS) if i["src"].endswith("/appIconAlt.png")]
    page.wait_for_timeout(1000)  # the menu fades in; the shot is for a person to judge
    shot(page, "app_icon_apps_menu_%s" % theme)
    assert alt and all(i["done"] and i["shown"] and (i["width"], i["height"]) == (36, 36) for i in alt)
    assert all(_is_packaged_icon(page, i) for i in alt), "the %s Apps menu drew Splunk's placeholder" % theme

    try:
        web.open_view(page, "launcher", "home", settle_ms=2000)
    except splk_ui.UiError as exc:
        pytest.fail("Opening the launcher as the throwaway admin failed: %s" % exc)
    assert page.evaluate(_DARK_JS) == (theme == "dark"), "the launcher was not drawn in the %s theme" % theme
    icons = _icons(page)
    shot(page, "app_icon_launcher_%s" % theme)
    assert icons and all(i["done"] and (i["width"], i["height"]) == (36, 36) for i in icons)
    assert all(_is_packaged_icon(page, i) for i in icons), "the %s launcher drew Splunk's placeholder" % theme
