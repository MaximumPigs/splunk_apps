"""UI tests for easyadmin's App management page, in a real browser.

Every test that changes something works on macros it creates itself in the
search app (named ``easyadmin_ui_*``) and deletes afterwards from wherever
the test left them. Each checks what a person sees and, after Apply, splunkd
itself through the admin REST client.
"""

import re
import time
import urllib.parse

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import expect

from splk import ux as splk_ux
from splk.rest import SplunkError
from splk.sandbox import new_name
from easyadmin_panel_sections import expand_panel_sections
from easyadmin_ui_scan import assert_accessible

APP = "easyadmin"
VIEW = "app_management"
ROOT = "#easyadmin-apps"
READY = ROOT + " .ea-grid"


def q(name):
    return urllib.parse.quote(name, safe="")


_STARTED_MS = int(time.time() * 1000)
_swept = []


def _sweep_orphans(client):
    """Delete ``easyadmin_ui_<ms>`` macros left by an interrupted earlier run, once per process.

    The select-all tests count what the name filter shows, so one orphan makes
    them fail ("3 objects selected", expected 2). Only names stamped before this
    process started are removed, so a macro made by a running test is safe.
    """
    if _swept:
        return
    _swept.append(True)
    for app in ("search", "launcher"):
        try:
            # Every owner ("-"), not "nobody": a private macro is listed only in its owner's
            # namespace, and the admin's private one (easyadmin_ui_priv_<ms>) left by a run
            # cut off by a splunkd restart made eight tests here count one object too many.
            entries = client.request("GET", "/servicesNS/-/%s/admin/macros" % app,
                                     {"count": 0, "search": "name=easyadmin_ui_*"})["entry"]
        except SplunkError:
            continue
        for entry in entries:
            # Also the conf tab's clashing macro (easyadmin_ui_conf_<ms>): its fixture
            # swallows a failed delete, and one left over made these counts one too high.
            # A clone left behind (``_clone1``, ``_clone1(1)``) would also break those counts,
            # as would a private one of the Owner and Sharing filter test or the conf tab's, or a
            # range test's (``_range_row``).
            found = re.fullmatch(r"easyadmin_ui_(?:conf_|priv_|private_)?(\d{13})(?:_clone\d+|_range_row)?(?:\(\d+\))?",
                                 entry["name"])
            acl = entry["acl"]
            if found and int(found.group(1)) < _STARTED_MS and acl["app"] == app:
                owner = acl["owner"] if acl.get("sharing") == "user" else "nobody"
                try:
                    client.request("DELETE", "/servicesNS/%s/%s/admin/macros/%s"
                                   % (q(owner), app, q(entry["name"])))
                except SplunkError:
                    pass


@pytest.fixture
def macro(sandbox_client):
    """Create a local macro in search; delete it afterwards from search or launcher."""
    _sweep_orphans(sandbox_client)
    made = []

    def create(definition="index=_internal", args=None, suffix=""):
        # ``suffix`` is a macro's "(N)": the name's stamp stays in front of it.
        name = "easyadmin_ui_%d%s" % (int(time.time() * 1000), suffix)
        form = {"name": name, "definition": definition}
        if args:
            form["args"] = args
        sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros", form)
        made.append(name)
        return name

    yield create
    for name in made:
        stem = re.sub(r"\(\d+\)$", "", name)
        clone = re.compile(re.escape(stem) + r"_clone\d+(?:\(\d+\))?")
        for app in ("search", "launcher"):
            doomed = [name]
            # A staged clone Apply made is named for its original, so it is found by that.
            try:
                entries = sandbox_client.request("GET", "/servicesNS/nobody/%s/admin/macros" % app,
                                                 {"count": 0, "search": "name=%s_clone*" % stem})["entry"]
                doomed += [e["name"] for e in entries if clone.fullmatch(e["name"]) and e["acl"]["app"] == app]
            except SplunkError:
                pass
            for doomed_name in doomed:
                try:
                    sandbox_client.request("DELETE", "/servicesNS/nobody/%s/admin/macros/%s" % (app, q(doomed_name)))
                except SplunkError:
                    pass


def _open(open_view, builtin=True):
    page = open_view(APP, VIEW, ready=READY)
    if builtin:
        # search and launcher are built-in apps, hidden until asked for.
        page.locator(ROOT + ' input[data-fid="builtin"]').check()
        page.wait_for_selector(ROOT + ' .ea-app[data-app="search"]')
    return page


def _room_to_drag(page):
    """Make the window tall enough to hold every app box.

    Playwright's drag starts with a press and one move: when the target box is
    outside the window the browser never starts the drag (observed once the dev
    target had 30 apps: no dragstart, nothing staged), so a drag needs both ends
    on screen.
    """
    page.set_viewport_size({"width": 1440, "height": 2600})


HIDE = ROOT + ' input[data-fid="hide-empty"]'
HIDDEN_AREA = ROOT + ' .ea-hidden-area[data-kind="empty"].ea-show'
BUILTIN_AREA = ROOT + ' .ea-hidden-area[data-kind="builtin"].ea-show'


def _show_empty_apps(page):
    """Untick "Hide apps with no matching objects", so every box is a drop target as before."""
    page.locator(HIDE).uncheck()


def _an_empty_app(page):
    """Name an app that lists no object on this target: its box shows only once the switch is unticked.

    Not a fixed app: even launcher holds a view, a nav and tags here, and what
    each dev instance ships differs. Leaves the switch ticked.
    """
    tick = page.locator(HIDE)
    names = lambda: set(page.locator(ROOT + " .ea-app").evaluate_all(
        "nodes => nodes.map(n => n.getAttribute('data-app'))"))
    tick.check()
    on_show = names()
    tick.uncheck()
    every = names()
    tick.check()
    # A box that only the switch hides, and that takes a drop (a new-app box is staged, so always on show).
    empty = sorted(every - on_show)
    if not empty:
        pytest.skip("this target has no app without objects: the switch has nothing to hide")
    return empty[0]


def _begin_drag(page, row):
    """Press on ``row`` and move a little: the drag starts and the page reacts to it."""
    row.hover()
    box = row.bounding_box()
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2 + 10, box["y"] + box["height"] / 2 + 10, steps=3)


def _open_hidden_area(page, area=HIDDEN_AREA):
    """Wait for a drop area ("Hidden apps" unless told otherwise) to appear mid-drag, then hover it so its list opens."""
    area = page.locator(area)
    area.wait_for()
    box = area.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=5)


def _hover_hidden_app(page, app):
    """Move onto a listed hidden app (the list opens when the area is hovered)."""
    target = page.locator(ROOT + ' .ea-hidden-target[data-app="%s"]' % app)
    target.wait_for()
    box = target.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=5)


def _drag_to_hidden_app(page, row, app, area=HIDDEN_AREA):
    """Drag ``row`` onto ``app`` in a drop area ("Hidden apps" unless told otherwise), as a person would with the pointer."""
    _begin_drag(page, row)
    _open_hidden_area(page, area)
    _hover_hidden_app(page, app)
    page.mouse.up()


def _object(page, app, name):
    """The row of the object called exactly ``name`` (not one whose badges contain the text)."""
    return page.locator('%s .ea-app[data-app="%s"] .ea-object:has(.ea-object-name:text-is("%s"))'
                        % (ROOT, app, name))


def _moving_out(page, app, name):
    """The struck-through row an object keeps in the app a staged move takes it from."""
    return page.locator('%s .ea-app[data-app="%s"] .ea-moving-out:has(.ea-object-name:text-is("%s"))'
                        % (ROOT, app, name))


def _struck(row):
    """Whether the row's name is drawn with a line through it (computed style, not the class)."""
    return "line-through" in row.locator(".ea-object-name").evaluate(
        "n => getComputedStyle(n).textDecorationLine")


_COLOURS_JS = """n => {
    const opaque = bg => {
        const m = bg.match(/rgba?\\(([^)]+)\\)/);
        const parts = m ? m[1].split(/[ ,\\/]+/).filter(Boolean) : [];
        return parts.length === 3 || (parts.length === 4 && parseFloat(parts[3]) > 0.5);
    };
    let b = n;
    while (b && b.nodeType === 1 && !opaque(getComputedStyle(b).backgroundColor)) { b = b.parentElement; }
    return [getComputedStyle(n).color,
            getComputedStyle(b && b.nodeType === 1 ? b : document.body).backgroundColor];
}"""


def _contrast(locator):
    """WCAG contrast ratio of an element's text against the first opaque background at or above it."""
    text, background = locator.evaluate(_COLOURS_JS)
    lights = [splk_ux.relative_luminance(splk_ux.parse_css_color(c)) for c in (text, background)]
    return (max(lights) + 0.05) / (min(lights) + 0.05)


def _check_moving_out_row(origin):
    """The struck "moving to" row reads as struck and is legible: name and label at WCAG AA (4.5)."""
    assert _struck(origin)
    assert _contrast(origin.locator(".ea-object-name")) >= 4.5
    assert _contrast(origin.locator(".ea-badge-changed").first) >= 4.5


def _apply(page):
    """Click Apply, accept the confirmation, wait for the reloaded model. Returns the prompt."""
    seen = {}

    def answer(dialog):
        seen["message"] = dialog.message
        dialog.accept()
    page.once("dialog", answer)
    page.locator(ROOT + " .ea-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-success, " + ROOT + " .ea-message.ea-error")
    # As on the role page: wait for the busy line to go, or the old model is still shown.
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")
    page.wait_for_selector(READY)
    return seen.get("message")


def _acl(client, app, name):
    return client.request("GET", "/servicesNS/nobody/%s/admin/macros/%s" % (app, q(name)))["entry"][0]["acl"]


def test_apps_are_boxes_in_alphabetical_order_with_a_legend(open_view, shot, page_log):
    """Every app is its own box, in alphabetical order; the legend names every type's icon."""
    page = _open(open_view)
    shot(page, "app_management")
    apps = page.locator(ROOT + " .ea-app").evaluate_all("nodes => nodes.map(n => n.getAttribute('data-app'))")
    # Alphabetical by the title each box shows (the app's label).
    titles = [t.strip().lower() for t in page.locator(ROOT + " .ea-app-title").all_inner_texts()]
    assert titles == sorted(titles)
    assert {"easyadmin", "search", "launcher"} <= set(apps)
    legend = page.locator(ROOT + " .ea-legend-types li").all_inner_texts()
    assert "Search macro" in [t.strip() for t in legend] and len(legend) == 20
    # Each type has its own icon, and every object row shows one named for assistive tech.
    shapes = page.locator(ROOT + " .ea-legend-types svg").evaluate_all(
        "nodes => nodes.map(n => n.innerHTML)")
    assert len(set(shapes)) == len(shapes)
    labels = page.locator(ROOT + ' .ea-object svg[role="img"]').evaluate_all(
        "nodes => nodes.map(n => n.getAttribute('aria-label'))")
    assert labels and all(labels)
    assert page_log(page).page_errors == []


# Item 166: with easyadmin_common.js missing nothing reloads the page into the saved theme,
# so ?theme= decides what Splunk draws and both palettes are checked in a real browser.
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_shared_script_that_does_not_load_is_reported_not_left_loading(
        open_view, page, shot, alert_follows_theme, theme):
    """Item 159: the page needs easyadmin_common.js. If it does not arrive (an interrupted
    download, a Splunk Web that ran the page script first), the panel says so and what to do,
    instead of "Loading apps..." for ever. Both of the file's URLs are refused: the script= one
    and the path RequireJS falls back to."""
    page.route("**/easyadmin_common.js*", lambda route: route.abort())
    page = open_view(APP, VIEW, theme=theme, ready=ROOT + " .ea-message.ea-error")
    shot(page, "app_management-shared-script-missing-%s" % theme)
    alert = page.locator(ROOT + ' .ea-message.ea-error[role="alert"]')
    assert alert.count() == 1
    text = alert.inner_text()
    assert '"easyadmin_common"' in text
    assert "Reload the page" in text
    # Item 166: the alert is in the palette of the theme Splunk drew (dark under dark).
    assert alert_follows_theme(page, ROOT, ROOT + " .ea-message.ea-error") == theme
    assert "App management could not start" in text
    assert "Loading apps" not in page.locator(ROOT).inner_text()


def test_builtin_apps_are_hidden_until_asked_for(open_view):
    """Splunk's own apps (launcher, the Monitoring Console...) only appear with "Show Splunk's
    built-in apps"; Search & Reporting is always shown, as users keep their objects there."""
    page = _open(open_view, builtin=False)
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 0
    assert page.locator(ROOT + ' .ea-app[data-app="search"]').count() == 1
    assert page.locator(ROOT + ' .ea-app[data-app="easyadmin"]').count() == 1
    assert "built-in apps are hidden" in page.locator(ROOT + " .ea-summary").inner_text()
    page.locator(ROOT + ' input[data-fid="builtin"]').check()
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 1


def test_type_menu_shows_common_types_first(open_view, shot):
    """The type menu starts with the common types ticked; administrator types such as
    navigation menus are hidden until ticked, and the menu closes with Escape."""
    page = _open(open_view, builtin=False)
    nav = _object(page, "easyadmin", "default")
    assert nav.count() == 0   # the app's navigation menu: an administrator's type
    assert _object(page, "easyadmin", "role_management").count() == 1   # a dashboard: common
    button = page.locator(ROOT + ' button[data-fid="types-button"]')
    assert button.inner_text().startswith("Types: 13 of 20")
    button.click()
    assert button.get_attribute("aria-expanded") == "true"
    menu = page.locator(ROOT + " #ea-types-menu")
    assert menu.locator('input[data-fid="type:view"]').is_checked()
    assert not menu.locator('input[data-fid="type:panel"]').is_checked()
    assert not menu.locator('input[data-fid="type:timerange"]').is_checked()
    shot(page, "app_management_types")
    menu.locator('input[data-fid="type:nav"]').check()
    assert nav.count() == 1
    assert page.locator(ROOT + " #ea-types-menu").count() == 1   # stays open while ticking
    page.keyboard.press("Escape")
    assert page.locator(ROOT + " #ea-types-menu").count() == 0
    assert button.inner_text().startswith("Types: 14 of 20")
    # Tabbing out of the open menu closes it too.
    button.click()
    page.locator(ROOT + ' input[data-fid="type:alertaction"]').focus()
    page.keyboard.press("Tab")
    assert page.locator(ROOT + " #ea-types-menu").count() == 0
    button.click()
    page.locator(ROOT + ' button[data-fid="types-2"]').click()   # None
    assert page.locator(ROOT + " .ea-object").count() == 0
    assert "No object types are selected" in page.locator(ROOT).inner_text()
    page.locator(ROOT + ' button[data-fid="types-1"]').click()   # All
    assert page.locator(ROOT + ' button[data-fid="types-button"]').inner_text().startswith("Types: all")


def test_app_filter_narrows_the_boxes(open_view):
    """"Filter apps by name" keeps only apps whose label or directory name contains the text."""
    page = _open(open_view)
    _app_filter(page, "easy")
    apps = page.locator(ROOT + " .ea-app").evaluate_all("nodes => nodes.map(n => n.getAttribute('data-app'))")
    assert apps == ["easyadmin"]
    _app_filter(page, "reporting")   # matches the label Search & Reporting
    apps = page.locator(ROOT + " .ea-app").evaluate_all("nodes => nodes.map(n => n.getAttribute('data-app'))")
    assert apps == ["search"]
    _app_filter(page, "no_such_app_anywhere")
    assert 'No apps match the filter "no_such_app_anywhere"' in page.locator(ROOT).inner_text()


def test_the_pointer_row_shows_in_the_light_theme(open_view, macro, shot):
    """Item 258: in the light theme an object row under the pointer is painted #e9edf1, as on Role and
    User management, not the near-white #f7f9fa that hardly differs from the page (contrast 1.06)."""
    name = macro()
    page = _open(open_view)
    page.evaluate("root => root.classList.remove('ea-dark')", page.locator(ROOT).element_handle())
    row = _object(page, "search", name)
    expect(row).to_have_count(1)
    page.mouse.move(0, 0)
    resting = row.evaluate("el => getComputedStyle(el).backgroundColor")
    row.hover()
    hovered = row.evaluate("el => getComputedStyle(el).backgroundColor")
    assert hovered == "rgb(233, 237, 241)" and hovered != resting
    shot(page, "app_management-row-hover-light")


PAUSE_MS = 250   # the page waits this long after the last keystroke before it filters


def _watch_redraws(page):
    """Count, from now on, how many grids and toolbars the page draws.

    A render replaces its parent, so the added node holds the grid; matching
    only the added node itself would miss that.
    """
    page.evaluate("""(root) => {
        window.__eaDraws = {grids: 0, bars: 0};
        const count = (node, selector) => node.nodeType === 1
            ? (node.matches(selector) ? 1 : 0) + node.querySelectorAll(selector).length : 0;
        new MutationObserver(records => {
            for (const record of records) {
                for (const node of record.addedNodes) {
                    window.__eaDraws.grids += count(node, '.ea-grid-wrap');
                    window.__eaDraws.bars += count(node, '.ea-toolbar');
                }
            }
        }).observe(document.querySelector(root), {childList: true, subtree: true});
    }""", ROOT)


def _redraws(page):
    return page.evaluate("() => Object.assign({}, window.__eaDraws)")


def _wait_drawn(page, attr, text):
    """Wait for the grid drawn with this filter text (data-filter or data-app-filter).

    The page filters after a pause in typing, so what is on screen right after a
    fill is the old list: wait for the state that proves the new render.
    """
    page.wait_for_function(
        "([attr, text]) => { const w = document.querySelector('#easyadmin-apps .ea-grid-wrap');"
        " return !!w && w.getAttribute(attr) === text; }", arg=[attr, text])


def _filter(page, text):
    """Fill "Filter objects by name" and wait for the list it produces."""
    page.locator(ROOT + " .ea-filter").fill(text)
    _wait_drawn(page, "data-filter", text)


def _app_filter(page, text):
    """Fill "Filter apps by name" and wait for the list it produces."""
    page.locator(ROOT + " .ea-app-filter").fill(text)
    _wait_drawn(page, "data-app-filter", text)


def _focus_state(page):
    return page.evaluate("() => { const a = document.activeElement;"
                         " return [a.className, a.value, a.selectionStart]; }")


def test_object_filter_waits_for_a_pause_then_renders_once(open_view, macro):
    """Typing a name quickly filters once, after the pause, and the field keeps focus and caret."""
    name = macro()
    page = _open(open_view)
    _watch_redraws(page)
    page.locator(ROOT + " .ea-filter").press_sequentially(name, delay=40)
    _wait_drawn(page, "data-filter", name)
    assert page.locator(ROOT + " .ea-object").count() == 1
    assert _object(page, "search", name).count() == 1
    assert _redraws(page) == {"grids": 1, "bars": 0}   # not one body redraw per character
    classes, value, caret = _focus_state(page)
    assert "ea-filter" in classes.split() and value == name and caret == len(name)


def test_app_filter_waits_for_a_pause_then_renders_once(open_view):
    """The same for "Filter apps by name": one redraw, focus and caret kept."""
    page = _open(open_view)
    _watch_redraws(page)
    page.locator(ROOT + " .ea-app-filter").press_sequentially("easyadmin", delay=40)
    _wait_drawn(page, "data-app-filter", "easyadmin")
    apps = page.locator(ROOT + " .ea-app").evaluate_all("nodes => nodes.map(n => n.getAttribute('data-app'))")
    assert apps == ["easyadmin"]
    assert _redraws(page) == {"grids": 1, "bars": 0}
    classes, value, caret = _focus_state(page)
    assert "ea-app-filter" in classes.split() and value == "easyadmin" and caret == len("easyadmin")


STATUS = ROOT + " [role=status]"


def _wait_status(page, text):
    """Wait for the polite live region to hold exactly ``text``.

    The count is written from a timer after the region is cleared, so wait for
    it. Exact comparison: "1 object" is a substring of "11 objects".
    """
    try:
        page.wait_for_function(
            "([sel, text]) => { const s = document.querySelector(sel);"
            " return !!s && s.textContent === text; }", arg=[STATUS, text], timeout=5000)
    except PlaywrightTimeout:
        pytest.fail("the status region holds %r, not %r" % (page.locator(STATUS).text_content(), text))


def _summary_sentence(page):
    """The count sentence the page shows: the first sentence of its summary line."""
    return re.match(r"^Showing .*?types?\)\.", page.locator(ROOT + " .ea-summary").inner_text()).group(0)


def test_object_filter_announces_the_count(open_view, macro):
    """After "Filter objects by name" narrows the list, a screen reader hears the new count."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    sentence = _summary_sentence(page)
    assert sentence.startswith("Showing 1 app and 1 object (")   # the types part depends on the Types menu
    _wait_status(page, sentence)


def test_app_filter_announces_the_count(open_view):
    """The same after "Filter apps by name"."""
    page = _open(open_view)
    _app_filter(page, "easyadmin")
    sentence = _summary_sentence(page)
    assert re.match(r"^Showing 1 app and \d+ objects? \(.*\)\.$", sentence)
    _wait_status(page, sentence)


def test_an_unchanged_count_is_announced_again(open_view, macro):
    """A filter change that leaves the count as it was still writes to the live region."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    sentence = _summary_sentence(page)
    assert sentence.startswith("Showing 1 app and 1 object (")
    _wait_status(page, sentence)
    page.evaluate("""(sel) => {
        window.__eaStatusChanges = 0;
        new MutationObserver(records => { window.__eaStatusChanges += records.length; })
            .observe(document.querySelector(sel), {childList: true, characterData: true, subtree: true});
    }""", STATUS)
    _filter(page, name[:-1])   # no other object shares the prefix, so the count is the same
    assert _summary_sentence(page) == sentence
    _wait_status(page, sentence)
    assert page.evaluate("() => window.__eaStatusChanges") >= 1


def test_a_later_render_does_not_reread_an_old_message(open_view, macro):
    """The count stays in the region when a later full render leaves the message as it was."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    assert "Staged 1 object for deletion" in page.locator(ROOT + " .ea-messages").inner_text()
    _app_filter(page, "search")
    sentence = _summary_sentence(page)
    assert sentence.startswith("Showing 1 app and 1 object (")
    _wait_status(page, sentence)
    page.locator(ROOT + ' input[data-fid="builtin"]').uncheck()   # a full render
    page.locator(ROOT + ' input[data-fid="builtin"]').check()
    page.wait_for_selector(ROOT + ' .ea-app[data-app="search"]')
    page.wait_for_timeout(300)
    assert page.locator(STATUS).text_content() == sentence


def test_the_types_menu_and_the_two_tick_boxes_announce_the_new_count(open_view, macro):
    """#359: each of these redraws the page; the region held the last filter's count, or nothing."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    one = _summary_sentence(page)
    assert one.startswith("Showing 1 app and 1 object (")
    _wait_status(page, one)
    # Types: a tick box, then the shortcuts. The macro type off leaves nothing listed, so the old count is wrong.
    page.locator(ROOT + ' button[data-fid="types-button"]').click()
    page.locator(ROOT + ' input[data-fid="type:macro"]').uncheck()
    nothing = _summary_sentence(page)
    assert nothing != one and nothing.startswith("Showing 0 apps and 0 objects (")
    _wait_status(page, nothing)
    page.locator(ROOT + ' button[data-fid="types-1"]').click()    # All
    everything = _summary_sentence(page)
    assert "all types" in everything
    _wait_status(page, everything)
    page.locator(ROOT + ' button[data-fid="types-2"]').click()    # None
    _wait_status(page, _summary_sentence(page))
    # The two tick boxes. Filtering by name first leaves that count in the region, as the issue observed.
    page.locator(ROOT + ' button[data-fid="types-0"]').click()    # Common types
    _filter(page, name)
    one = _summary_sentence(page)
    _wait_status(page, one)
    # Search & Reporting stays on show without the box, so the count is the same: it is announced all the same.
    page.evaluate("""(sel) => {
        window.__eaStatusChanges = 0;
        new MutationObserver(records => { window.__eaStatusChanges += records.length; })
            .observe(document.querySelector(sel), {childList: true, characterData: true, subtree: true});
    }""", STATUS)
    page.locator(ROOT + ' input[data-fid="builtin"]').uncheck()
    assert _summary_sentence(page) == one
    _wait_status(page, one)
    assert page.evaluate("() => window.__eaStatusChanges") >= 1
    page.locator(ROOT + ' input[data-fid="builtin"]').check()
    _wait_status(page, one)
    page.locator(HIDE).uncheck()
    _wait_status(page, _summary_sentence(page))
    page.locator(HIDE).check()
    _wait_status(page, _summary_sentence(page))


def test_a_click_in_the_pause_acts_on_the_list_shown(open_view, macro):
    """Until the pause ends the grid shows the old list, so a select-all tick acts on that list."""
    first, second = macro(), macro()
    shared = first
    while not second.startswith(shared):
        shared = shared[:-1]
    assert len(first) > len(shared), "the two macro names must differ"
    page = _open(open_view)
    page.locator(ROOT + " .ea-filter").fill(shared)
    # Wait on what the list shows (two rows), not on the page's own marker, so
    # the reproduction on code without the pause reaches the tick below.
    page.wait_for_function("(root) => document.querySelectorAll(root + ' .ea-object').length === 2", arg=ROOT)
    # One more character, matching only the first macro, then the tick, in one
    # call so the pause cannot run out in between on a slow machine.
    page.evaluate("""([root, text]) => {
        const input = document.querySelector(root + ' .ea-filter');
        input.value = text;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        document.querySelector(root + ' .ea-app[data-app="search"] .ea-select-app').click();
    }""", [ROOT, first[:len(shared) + 1]])
    assert "2 objects selected" in page.locator(ROOT + " .ea-selection").inner_text()
    _wait_drawn(page, "data-filter", first[:len(shared) + 1])
    # The select-all acted on the two rows shown before the pause; the second does not match the new text but
    # is ticked, so it stays listed (#358), and the count line says so.
    assert _object(page, "search", first).count() == 1 and _object(page, "search", second).count() == 1
    assert page.locator(ROOT + " .ea-object").count() == 2
    assert "1 object is listed only because it is selected." in page.locator(ROOT + " .ea-summary").inner_text()
    assert "2 objects selected" in page.locator(ROOT + " .ea-selection").inner_text()


def test_reload_during_the_pause_keeps_the_typed_filter(open_view, macro):
    """A full render in the pause (Reload) applies the typed text; no second redraw follows."""
    name = macro()
    page = _open(open_view)
    _watch_redraws(page)
    page.evaluate("""([root, text]) => {
        const input = document.querySelector(root + ' .ea-filter');
        input.value = text;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        document.querySelector(root + ' button[data-fid="reload"]').click();
    }""", [ROOT, name])
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")
    _wait_drawn(page, "data-filter", name)
    assert page.locator(ROOT + " .ea-filter").input_value() == name
    assert _object(page, "search", name).count() == 1 and page.locator(ROOT + " .ea-object").count() == 1
    page.evaluate("() => { window.__eaDraws = {grids: 0, bars: 0}; }")
    page.wait_for_timeout(PAUSE_MS + 50)   # a timer left behind would redraw by now
    assert _redraws(page) == {"grids": 0, "bars": 0}


def test_typing_and_deleting_a_character_in_the_pause_redraws_nothing(open_view):
    """A character typed and deleted before the pause ends leaves the grid as it was."""
    page = _open(open_view)
    _app_filter(page, "easy")   # one filter already applied, the other empty
    _watch_redraws(page)
    # Both edits of both fields in one call, so the pause cannot run out in
    # between on a slow machine.
    page.evaluate("""(root) => {
        const type = (selector, text) => {
            const input = document.querySelector(root + ' ' + selector);
            input.value = text;
            input.dispatchEvent(new Event('input', {bubbles: true}));
        };
        type('.ea-app-filter', 'easyx');
        type('.ea-app-filter', 'easy');
        type('.ea-filter', 'x');
        type('.ea-filter', '');
    }""", ROOT)
    page.wait_for_timeout(PAUSE_MS * 2)   # the timer has fired by now
    assert _redraws(page) == {"grids": 0, "bars": 0}
    grid = page.locator(ROOT + " .ea-grid-wrap")
    assert grid.get_attribute("data-app-filter") == "easy"
    assert grid.get_attribute("data-filter") == ""
    assert page.locator(ROOT + " .ea-app-filter").input_value() == "easy"
    assert page.locator(ROOT + " .ea-filter").input_value() == ""
    apps = page.locator(ROOT + " .ea-app").evaluate_all("nodes => nodes.map(n => n.getAttribute('data-app'))")
    assert apps == ["easyadmin"]
    # Positive control: a real change does redraw, so the observer is alive.
    _app_filter(page, "easyadmin")
    assert _redraws(page) == {"grids": 1, "bars": 0}


def test_select_all_in_an_app_selects_what_it_shows(open_view, macro):
    """One tick in an app's header selects every object shown in it; half-ticked when only some are."""
    first, second = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    box = page.locator(ROOT + ' .ea-app[data-app="search"]')
    box.locator(".ea-select-app").check()
    assert "2 objects selected" in page.locator(ROOT + " .ea-selection").inner_text()
    assert _object(page, "search", first).locator(".ea-select").is_checked()
    _object(page, "search", second).locator(".ea-select").uncheck()
    assert box.locator(".ea-select-app").evaluate("n => n.indeterminate") is True
    # As with any half-ticked box, a click selects them all; a second clears them.
    box.locator(".ea-select-app").click()
    assert "2 objects selected" in page.locator(ROOT + " .ea-selection").inner_text()
    box.locator(".ea-select-app").click()
    assert page.locator(ROOT + " .ea-selection strong").count() == 0


def _bar_text(page):
    """The selection bar's count, exactly ("1 object selected" is inside "11 objects selected")."""
    return page.locator(ROOT + " .ea-selection strong").inner_text()


def _same_focus(page, tick):
    """Is the focused element the very node ``tick`` points at (not a redrawn twin)?"""
    return tick.evaluate("n => document.activeElement === n")


def test_ticking_an_object_redraws_neither_grid_nor_toolbar(open_view, macro):
    """A tick updates the bar and the app's select-all in place: no grid or toolbar redraw, focus kept."""
    first, second = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    box = page.locator(ROOT + ' .ea-app[data-app="search"]')
    one = _object(page, "search", first).locator(".ea-select")
    two = _object(page, "search", second).locator(".ea-select")
    _watch_redraws(page)
    one.focus()
    page.keyboard.press("Space")
    assert _bar_text(page) == "1 object selected"
    assert box.locator(".ea-select-app").evaluate("n => n.indeterminate && !n.checked") is True
    assert _same_focus(page, one)
    two.check()
    assert _bar_text(page) == "2 objects selected"
    assert box.locator(".ea-select-app").evaluate("n => n.checked && !n.indeterminate") is True
    two.uncheck()
    one.uncheck()
    assert page.locator(ROOT + " .ea-selection strong").count() == 0
    assert box.locator(".ea-select-app").evaluate("n => !n.checked && !n.indeterminate") is True
    assert _redraws(page) == {"grids": 0, "bars": 0}


def test_select_all_in_an_app_redraws_neither_grid_nor_toolbar(open_view, macro):
    """The app's select-all ticks its own rows in place; the grid and toolbar are not drawn again."""
    first, second = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    box = page.locator(ROOT + ' .ea-app[data-app="search"]')
    _watch_redraws(page)
    box.locator(".ea-select-app").check()
    assert _bar_text(page) == "2 objects selected"
    assert _object(page, "search", first).locator(".ea-select").is_checked()
    assert _object(page, "search", second).locator(".ea-select").is_checked()
    box.locator(".ea-select-app").uncheck()
    assert page.locator(ROOT + " .ea-selection strong").count() == 0
    assert not _object(page, "search", first).locator(".ea-select").is_checked()
    assert not _object(page, "search", second).locator(".ea-select").is_checked()
    assert _redraws(page) == {"grids": 0, "bars": 0}


def test_ticking_with_the_permissions_panel_open_updates_its_count(open_view, macro):
    """The open "Edit permissions" panel follows the ticks and keeps what was chosen in it.

    On the old code the title and the draft already held (a full render rebuilt the panel
    from its draft); it fails first on the redraw assertion only.
    """
    first, second = macro(), macro()
    page = _open(open_view)
    dialogs = _Dialogs(page)
    _filter(page, "easyadmin_ui_")
    _object(page, "search", first).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="bulk-acl"]').click()
    page.locator(PANEL + " #ea-sharing").select_option("global")
    _watch_redraws(page)
    _object(page, "search", second).locator(".ea-select").check()
    assert page.locator(PANEL + " #ea-panel-title").inner_text() == "Permissions for 2 selected objects"
    assert page.locator(PANEL + " #ea-sharing").input_value() == "global"
    _object(page, "search", second).locator(".ea-select").uncheck()
    assert page.locator(PANEL + " #ea-panel-title").inner_text() == "Permissions for 1 selected object"
    assert page.locator(PANEL + " #ea-sharing").input_value() == "global"
    assert dialogs.seen == []
    assert _redraws(page) == {"grids": 0, "bars": 0}


def test_sharing_is_colour_coded_and_labelled(open_view, macro, sandbox_client):
    """Each object's sharing badge has its own colour class and says its level in words."""
    name = macro()
    sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros/%s/acl" % q(name),
                           {"sharing": "global", "owner": "admin", "perms.read": "*", "perms.write": "admin"})
    page = _open(open_view)
    _filter(page, name)
    badge = _object(page, "search", name).locator(".ea-share")
    assert badge.inner_text() == "All apps"
    assert "ea-share-global" in badge.get_attribute("class")
    colours = page.locator(ROOT + " .ea-sharing-key .ea-share").evaluate_all(
        "nodes => nodes.map(n => getComputedStyle(n).backgroundColor)")
    assert len(set(colours)) == 4   # private, this app, all apps, system


def test_filter_narrows_objects_and_says_when_nothing_matches(open_view, macro):
    """The filter keeps only objects whose name contains the text, and names a filter with no matches."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    assert page.locator(ROOT + " .ea-object").count() == 1
    assert _object(page, "search", name).count() == 1
    _filter(page, "no_such_object_anywhere")
    text = page.locator(ROOT).inner_text()
    assert 'No objects match the filter "no_such_object_anywhere"' in text
    # No app has a matching object, so the switch hides them all: the page says
    # that, not that the account sees no apps.
    assert page.locator(ROOT + " .ea-app").count() == 0
    assert "No apps are visible to your account" not in text
    assert 'No app has objects matching "no_such_object_anywhere"' in text
    # Unticked, every app stays on show, as a place to drop an object.
    _show_empty_apps(page)
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 1


def test_apps_with_no_matching_objects_hide_with_or_without_a_filter(open_view, macro):
    """"Hide apps with no matching objects" hides boxes that list nothing, whether or not text is typed."""
    name = macro()
    page = _open(open_view)
    tick = page.locator(HIDE)
    assert tick.is_checked()
    assert "Hide apps with no matching objects" in page.locator(ROOT + " .ea-toolbar").inner_text()
    assert 'drag objects over the "Hidden apps" area' in page.locator(ROOT + ' label.ea-check:has(input[data-fid="hide-empty"])').get_attribute("title")
    # Nothing typed: an app that holds no object is hidden all the same, and one that holds some shows.
    empty = _an_empty_app(page)
    launcher = page.locator(ROOT + ' .ea-app[data-app="%s"]' % empty)
    assert launcher.count() == 0
    assert page.locator(ROOT + ' .ea-app[data-app="search"]').count() == 1
    assert "with no matching objects" in page.locator(ROOT + " .ea-summary").inner_text()
    _filter(page, name)
    assert launcher.count() == 0
    assert page.locator(ROOT + ' .ea-app[data-app="search"]').count() == 1
    summary = page.locator(ROOT + " .ea-summary").inner_text()
    assert "with no matching objects" in summary and 'untick "Hide apps with no matching objects"' in summary
    tick.uncheck()
    assert launcher.count() == 1
    tick.check()
    assert launcher.count() == 0
    _filter(page, "")   # clearing the text: still hidden, as the switch is ticked
    assert launcher.count() == 0


def test_hide_switch_is_not_kept_across_page_loads(open_view):
    """Like the built-in toggle, the switch starts ticked on every visit."""
    page = _open(open_view)
    page.locator(HIDE).uncheck()
    assert not page.locator(HIDE).is_checked()
    page.reload()
    page.wait_for_selector(READY)
    assert page.locator(HIDE).is_checked()


def test_dragging_onto_a_hidden_app_stages_a_move(open_view, macro, sandbox_client, shot):
    """Hidden apps are listed in an area that appears during a drag; dropping on one does what its box does."""
    name = macro()
    page = _open(open_view)
    _room_to_drag(page)
    _filter(page, name)
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 0
    assert page.locator(HIDDEN_AREA).count() == 0   # only while dragging
    row = _object(page, "search", name)
    _begin_drag(page, row)
    _open_hidden_area(page)
    _hover_hidden_app(page, "launcher")
    listed = page.locator(ROOT + " .ea-hidden-target").evaluate_all(
        "nodes => nodes.map(n => n.getAttribute('data-app'))")
    assert "launcher" in listed
    assert "search" not in listed   # on show, so a box of its own
    assert page.locator(HIDDEN_AREA + " .ea-hidden-hint").inner_text() == "Hold here, then drop on a hidden app."
    assert page.locator(HIDDEN_AREA + " .ea-hidden-title").inner_text().startswith("Hidden apps (")
    shot(page, "app_management_hidden_apps_area")   # taken mid-drag, for the UX review
    # The same state in the other theme: the area only exists mid-drag, so flip the class the page sets itself.
    page.evaluate("root => root.classList.toggle('ea-dark')", page.locator(ROOT).element_handle())
    shot(page, "app_management_hidden_apps_area_other_theme")
    page.mouse.up()
    assert 'Staged a move of 1 object to "Home" (launcher)' in page.locator(ROOT + " .ea-messages").inner_text()
    moved = _object(page, "launcher", name)   # the app now has a staged change, so its box shows
    assert moved.count() == 1 and "moving from search" in moved.inner_text()
    assert page.locator(HIDDEN_AREA).count() == 0   # gone with the drag
    assert page.locator(ROOT + " .ea-apply").inner_text() == "Apply changes to 1 object"
    assert _acl(sandbox_client, "search", name)["app"] == "search"   # nothing written until Apply


def test_dragging_onto_a_hidden_app_works_with_no_filter(open_view, macro, sandbox_client):
    """The owner's case: no filter applied, an empty app is hidden, and the area still reaches it."""
    name = macro()
    page = _open(open_view)
    _room_to_drag(page)
    empty = _an_empty_app(page)
    assert page.locator(ROOT + ' .ea-app[data-app="%s"]' % empty).count() == 0
    _drag_to_hidden_app(page, _object(page, "search", name), empty)
    assert 'Staged a move of 1 object to' in page.locator(ROOT + " .ea-messages").inner_text()
    # The app's label, with its id in brackets when the two differ.
    assert empty in page.locator(ROOT + " .ea-messages").inner_text()
    assert _object(page, empty, name).count() == 1
    assert _acl(sandbox_client, "search", name)["app"] == "search"   # nothing written until Apply


def test_dropping_a_default_object_on_a_hidden_app_stages_a_copy(open_view, sandbox_client, cleanup_launcher_macros):
    """Through the area, as on a box, an object in a default folder is copied rather than moved."""
    name = _shipped_search_macro(sandbox_client)
    cleanup_launcher_macros.append(name)
    page = _open(open_view)
    _room_to_drag(page)
    _filter(page, name)
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 0
    _drag_to_hidden_app(page, _object(page, "search", name), "launcher")
    text = page.locator(ROOT + " .ea-messages").inner_text()
    assert 'Staged a copy of 1 object into "Home" (launcher).' in text
    ghost = page.locator(ROOT + ' .ea-app[data-app="launcher"] .ea-ghost:has(.ea-object-name:text-is("%s"))' % name)
    assert ghost.count() == 1 and "copy from search" in ghost.inner_text()


def test_apps_hidden_by_the_app_filter_are_listed_in_the_hidden_apps_area(open_view, macro, sandbox_client):
    """Item 145: an app that "Filter apps by name" hides is listed in "Hidden apps" too, and takes a drop."""
    name = macro()
    page = _open(open_view)
    _room_to_drag(page)
    _app_filter(page, "search")
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 0
    assert page.locator(ROOT + ' .ea-app[data-app="search"]').count() == 1
    summary = page.locator(ROOT + " .ea-grid-wrap .ea-summary").inner_text()
    _begin_drag(page, _object(page, "search", name))
    _open_hidden_area(page)
    listed = page.locator(HIDDEN_AREA + " .ea-hidden-target").evaluate_all(
        "nodes => nodes.map(n => n.getAttribute('data-app'))")
    assert "launcher" in listed
    assert "search" not in listed   # on show, so a box of its own
    _hover_hidden_app(page, "launcher")
    page.mouse.up()
    assert 'Staged a move of 1 object to "Home" (launcher)' in page.locator(ROOT + " .ea-messages").inner_text()
    assert _object(page, "launcher", name).count() == 1   # staged, so the box shows
    assert _acl(sandbox_client, "search", name)["app"] == "search"   # nothing written until Apply
    # The drop areas are separate from the summary: it counts only the apps the switch hid (those that match
    # the filter), not every app the filter hides.
    matching = [n for n in listed if "search" in n]
    count = re.search(r"(\d+) apps? with no matching objects", summary)
    assert (int(count.group(1)) if count else 0) == len(matching)


def test_builtin_apps_hidden_by_the_app_filter_stay_in_the_builtin_area(open_view, macro):
    """Item 145: with built-in apps unticked, the app filter does not drop a built-in app from its area."""
    name = macro()
    page = _open(open_view, builtin=False)
    _room_to_drag(page)
    _app_filter(page, "search")
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 0
    _begin_drag(page, _object(page, "search", name))
    _open_hidden_area(page, BUILTIN_AREA)
    listed = page.locator(BUILTIN_AREA + " .ea-hidden-target").evaluate_all(
        "nodes => nodes.map(n => n.getAttribute('data-app'))")
    assert "launcher" in listed
    other = page.locator(HIDDEN_AREA + " .ea-hidden-target")
    assert "launcher" not in (other.evaluate_all("nodes => nodes.map(n => n.getAttribute('data-app'))") if other.count() else [])
    page.mouse.move(1400, 300, steps=5)   # past the last box
    page.mouse.up()
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_a_cancelled_drag_removes_the_hidden_apps_area(open_view, macro):
    """Letting go over empty space ends the drag: the area goes and nothing is staged."""
    name = macro()
    page = _open(open_view)
    _room_to_drag(page)
    _filter(page, name)
    _begin_drag(page, _object(page, "search", name))
    _open_hidden_area(page)
    _hover_hidden_app(page, "launcher")
    page.mouse.move(1400, 300, steps=5)   # past the last box
    page.mouse.up()
    page.locator(HIDDEN_AREA).wait_for(state="detached")
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 0


def test_no_hidden_apps_area_when_nothing_is_hidden(open_view, macro):
    """The area appears only when the switch has hidden an app: not once it is unticked."""
    name = macro()
    page = _open(open_view)
    _room_to_drag(page)
    _filter(page, name)
    _show_empty_apps(page)
    _begin_drag(page, _object(page, "search", name))
    page.wait_for_timeout(500)
    assert page.locator(HIDDEN_AREA).count() == 0
    page.mouse.up()


def test_no_app_has_an_object_to_list_says_so(open_view):
    """With no object type chosen, the switch hides every box and the page says why, not that no app is visible."""
    page = _open(open_view)
    page.locator(ROOT + ' button[data-fid="types-button"]').click()
    page.locator(ROOT + ' button[data-fid="types-2"]').click()   # None
    page.keyboard.press("Escape")
    assert page.locator(ROOT + " .ea-app").count() == 0
    assert "No app has any object to list." in page.locator(ROOT + " .ea-empty").inner_text()


def test_builtin_apps_are_reached_through_their_own_area_while_dragging(open_view, macro, sandbox_client, shot):
    """Hidden built-in apps get a "Built-in apps" area of their own, apart from "Hidden apps"."""
    name = macro()
    page = _open(open_view, builtin=False)
    _room_to_drag(page)
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 0
    assert "Built-in apps" in page.locator(ROOT + ' label.ea-check:has(input[data-fid="builtin"])').get_attribute("title")
    row = _object(page, "search", name)
    _begin_drag(page, row)
    _open_hidden_area(page, BUILTIN_AREA)
    _hover_hidden_app(page, "launcher")
    area = page.locator(BUILTIN_AREA)
    assert area.locator(".ea-hidden-title").inner_text().startswith("Built-in apps (")
    assert area.locator(".ea-hidden-hint").inner_text() == "Hold here, then drop on a built-in app."
    listed = area.locator(".ea-hidden-target").evaluate_all("nodes => nodes.map(n => n.getAttribute('data-app'))")
    assert "launcher" in listed and "search" not in listed
    # Each area lists only its own apps: no built-in app in "Hidden apps" while the tick box hides it.
    other = page.locator(HIDDEN_AREA + " .ea-hidden-target")
    assert "launcher" not in (other.evaluate_all("nodes => nodes.map(n => n.getAttribute('data-app'))") if other.count() else [])
    shot(page, "app_management_builtin_apps_area")   # mid-drag, for the UX review
    page.evaluate("root => root.classList.toggle('ea-dark')", page.locator(ROOT).element_handle())
    shot(page, "app_management_builtin_apps_area_other_theme")
    page.mouse.up()
    assert 'Staged a move of 1 object to "Home" (launcher)' in page.locator(ROOT + " .ea-messages").inner_text()
    assert _object(page, "launcher", name).count() == 1   # staged, so the box shows
    assert page.locator(BUILTIN_AREA).count() == 0   # gone with the drag
    assert _acl(sandbox_client, "search", name)["app"] == "search"   # nothing written until Apply


def _stub_hidden_apps(page, count):
    """Add ``count`` apps with no objects to the model, so the switch hides them all.

    They sort last ("ZZ hidden app 000"...), which makes the last one known. They
    do not exist on the target: never Apply in a test that uses this. No objects,
    so the page stays under the size that turns on lazy drawing.
    """
    import json

    def stub(route):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        if route.request.method != "GET" or "name" in query:
            route.continue_()
            return
        response = route.fetch()
        document = response.json()
        app_template = next(a for a in document["apps"] if a.get("target") and not a.get("builtin"))
        for i in range(count):
            document["apps"].append(dict(app_template, name="zz_hidden_app_%03d" % i,
                                         label="ZZ hidden app %03d" % i, builtin=False, target=True))
        route.fulfill(response=response, body=json.dumps(document),
                      headers={**response.headers, "content-type": "application/json"})

    page.route("**/services/easyadmin/apps?**", stub)


_FULLY_SHOWN = """(list) => {
    const box = list.getBoundingClientRect();
    const top = Math.max(box.top, 0), bottom = Math.min(box.bottom, window.innerHeight);
    const left = Math.max(box.left, 0), right = Math.min(box.right, window.innerWidth);
    return Array.from(list.querySelectorAll('.ea-hidden-target')).filter(n => {
        const r = n.getBoundingClientRect();
        return r.top >= top && r.bottom <= bottom && r.left >= left && r.right <= right;
    }).length;
}"""
STRIP = HIDDEN_AREA + ' .ea-hidden-scroll[data-dir="%s"]'



def test_a_long_hidden_apps_list_shows_many_apps_at_once(open_view, macro, page, shot):
    """With hundreds of hidden apps the list is a wide panel of columns, not 13 rows in a narrow box."""
    _stub_hidden_apps(page, 300)
    name = macro()
    _open(open_view)
    _filter(page, name)
    _begin_drag(page, _object(page, "search", name))
    _open_hidden_area(page)
    page.locator(HIDDEN_AREA + " .ea-hidden-list").wait_for()
    listed = page.locator(HIDDEN_AREA + " .ea-hidden-target").count()
    assert listed >= 300
    shown = page.locator(HIDDEN_AREA + " .ea-hidden-list").evaluate(_FULLY_SHOWN)
    assert shown >= 60, "%d of %d hidden apps fully visible" % (shown, listed)
    box = page.locator(HIDDEN_AREA + " .ea-hidden-list").bounding_box()
    assert box["y"] >= 0 and box["x"] >= 0
    assert box["x"] + box["width"] <= page.viewport_size["width"]
    shot(page, "app_management_hidden_apps_long_list")
    page.evaluate("root => root.classList.toggle('ea-dark')", page.locator(ROOT).element_handle())
    shot(page, "app_management_hidden_apps_long_list_other_theme")
    page.mouse.up()


def test_every_hidden_app_is_reached_by_holding_over_the_more_strip(open_view, macro, page):
    """No wheel and no browser autoscroll: holding over "more apps" scrolls the list until the last app shows."""
    _stub_hidden_apps(page, 300)
    name = macro()
    _open(open_view)
    _filter(page, name)
    _begin_drag(page, _object(page, "search", name))
    _open_hidden_area(page)
    down, up = page.locator(STRIP % "down"), page.locator(STRIP % "up")
    down.wait_for(state="visible")
    expect(up).to_be_hidden()
    assert "more apps" in down.inner_text()
    box = down.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    last = page.locator(HIDDEN_AREA + ' .ea-hidden-target[data-app="zz_hidden_app_299"]')

    def last_shown():
        # Measured each time: the list grows when the strip at its end goes.
        list_box = page.locator(HIDDEN_AREA + " .ea-hidden-list").bounding_box()
        r = last.bounding_box()
        return r is not None and r["y"] >= list_box["y"] and r["y"] + r["height"] <= list_box["y"] + list_box["height"]

    page.mouse.move(x, y, steps=5)
    deadline = time.time() + 10
    while not last_shown() and time.time() < deadline:
        page.mouse.move(x, y + 1)   # a pointer that keeps still fires no dragover in some browsers
        page.mouse.move(x, y)
        page.wait_for_timeout(100)
    assert last_shown(), "the last hidden app was not reached by holding over the strip"
    # Retrying: the strips are redrawn on the scroll timer's next tick, which can follow the last app showing.
    expect(down).to_be_hidden()
    expect(up).to_be_visible()
    _hover_hidden_app(page, "zz_hidden_app_299")
    page.mouse.up()
    assert 'Staged a move of 1 object to "ZZ hidden app 299" (zz_hidden_app_299)' in \
        page.locator(ROOT + " .ea-messages").inner_text()


def test_opening_one_hidden_list_closes_the_other(open_view, macro, page):
    """The two lists share the space above the row, so only one is open at a time."""
    _stub_hidden_apps(page, 5)
    name = macro()
    _open(open_view, builtin=False)
    _filter(page, name)
    _begin_drag(page, _object(page, "search", name))
    _open_hidden_area(page)
    assert "ea-hidden-open" in page.locator(HIDDEN_AREA).get_attribute("class")
    _open_hidden_area(page, BUILTIN_AREA)
    assert "ea-hidden-open" in page.locator(BUILTIN_AREA).get_attribute("class")
    assert "ea-hidden-open" not in page.locator(HIDDEN_AREA).get_attribute("class")
    expect(page.locator(BUILTIN_AREA + " .ea-hidden-list")).to_be_visible()
    expect(page.locator(HIDDEN_AREA + " .ea-hidden-list")).to_be_hidden()
    page.mouse.up()


def test_the_hidden_list_stays_clear_of_the_open_panel(open_view, macro, page):
    """With a panel open on the right, the areas and their list stay to its left."""
    _stub_hidden_apps(page, 300)
    name = macro()
    _open(open_view, builtin=False)   # built-in apps hidden too, so both areas stand in the row
    _filter(page, name)
    row = _object(page, "search", name)
    row.locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.wait_for_selector(ROOT + " #ea-panel-title")
    panel_left = page.locator(ROOT + " .ea-panel").bounding_box()["x"]
    box = row.bounding_box()
    assert box["x"] + box["width"] <= panel_left, "the dragged row is under the panel"
    _begin_drag(page, row)
    _open_hidden_area(page)
    page.locator(HIDDEN_AREA + " .ea-hidden-list").wait_for()
    for selector in (HIDDEN_AREA, BUILTIN_AREA, HIDDEN_AREA + " .ea-hidden-list"):
        if page.locator(selector).count():
            r = page.locator(selector).bounding_box()
            assert r["x"] + r["width"] <= panel_left, "%s reaches under the panel" % selector
            assert r["x"] >= 0
    page.mouse.up()


def test_no_builtin_area_when_built_in_apps_are_shown(open_view, macro):
    """Ticking "Show Splunk's built-in apps" puts the boxes on show, so there is no area for them."""
    name = macro()
    page = _open(open_view)
    _room_to_drag(page)
    _begin_drag(page, _object(page, "search", name))
    page.wait_for_timeout(500)
    assert page.locator(BUILTIN_AREA).count() == 0
    page.mouse.up()


def test_app_boxes_are_wide_enough_for_long_names(open_view):
    """Boxes are at least 460px wide where the window has room, so names wrap less."""
    page = _open(open_view)
    page.set_viewport_size({"width": 1800, "height": 900})
    widths = page.locator(ROOT + " .ea-app").evaluate_all("nodes => nodes.map(n => n.getBoundingClientRect().width)")
    assert widths and min(widths) >= 459


def test_staged_and_new_apps_show_whatever_the_switch_says(open_view, macro, cleanup_launcher_macros):
    """A box with staged changes and a pending new app stay on show while the switch hides the rest."""
    name = macro()
    cleanup_launcher_macros.append(name)
    page = _open(open_view)
    _stage_new_app(page)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="copy-selected"]').click()
    _filter(page, "no_such_object_anywhere")
    assert page.locator(ROOT + ' .ea-app[data-app="%s"]' % NEW_APP).count() == 1
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 1
    assert page.locator(ROOT + ' .ea-app[data-app="easyadmin"]').count() == 0   # nothing staged: hidden


def test_drag_to_another_app_stages_a_move_and_apply_makes_it(open_view, macro, sandbox_client, shot):
    """Dragging an object onto another app's box stages a move, marked on the object; Apply moves it."""
    name = macro()
    page = _open(open_view)
    _show_empty_apps(page)   # the switch would hide launcher's box while filtering
    _room_to_drag(page)
    _filter(page, name)
    # Dropped back on its own app: nothing is staged, and the page says so.
    _object(page, "search", name).drag_to(page.locator(ROOT + ' .ea-app[data-app="search"] .ea-app-head'))
    assert "Nothing to do" in page.locator(ROOT + " .ea-messages").inner_text()
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    _object(page, "search", name).drag_to(page.locator(ROOT + ' .ea-app[data-app="launcher"]'))
    assert 'Staged a move of 1 object to "Home" (launcher)' in page.locator(ROOT + " .ea-messages").inner_text()
    moved = _object(page, "launcher", name)
    assert moved.count() == 1
    assert "moving from search" in moved.inner_text()
    assert "ea-changed" in moved.get_attribute("class")
    assert page.locator(ROOT + " .ea-apply").inner_text() == "Apply changes to 1 object"
    # Until Apply the object is still listed where it is: struck through.
    assert _moving_out(page, "search", name).count() == 1
    shot(page, "app_management_staged_move")
    # Nothing is written until Apply.
    assert _acl(sandbox_client, "search", name)["app"] == "search"

    prompt = _apply(page)
    assert "move 1 object" in prompt
    assert _acl(sandbox_client, "launcher", name)["app"] == "launcher"
    success = page.locator(ROOT + " .ea-message.ea-success").inner_text()
    assert "Applied changes to 1 object:" in success
    assert 'Moved search macro "%s" to "launcher".' % name in success
    assert "moving from" not in _object(page, "launcher", name).inner_text()
    # Moved: nothing is left in the old app.
    assert _object(page, "search", name).count() == 0


def test_select_and_bulk_move_with_the_keyboard_controls(open_view, macro, sandbox_client):
    """Ticking objects and choosing an app in "Move to app" stages a move without dragging."""
    first, second = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    for name in (first, second):
        _object(page, "search", name).locator(".ea-select").check()
    assert "2 objects selected" in page.locator(ROOT + " .ea-selection").inner_text()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="move-selected"]').click()
    assert _object(page, "launcher", first).count() == 1 and _object(page, "launcher", second).count() == 1
    _apply(page)
    assert _acl(sandbox_client, "launcher", first)["app"] == "launcher"
    assert _acl(sandbox_client, "launcher", second)["app"] == "launcher"


def test_panel_shows_settings_and_stages_permission_changes(open_view, macro, sandbox_client, shot):
    """Clicking an object opens a panel with every setting; changing sharing there is staged and applied."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    panel.locator(".ea-settings").wait_for()
    assert "index=_internal" in panel.locator(".ea-settings").inner_text()
    panel.locator("#ea-sharing").select_option("global")
    assert "permissions changed" in _object(page, "search", name).inner_text()
    assert "Staged:" in panel.inner_text()
    shot(page, "app_management_panel")
    page.keyboard.press("Escape")
    assert page.locator(ROOT + " .ea-panel").count() == 0

    prompt = _apply(page)
    assert "change the permissions of 1 object" in prompt
    assert _acl(sandbox_client, "search", name)["sharing"] == "global"


def test_delete_is_staged_and_discard_drops_it(open_view, macro, sandbox_client):
    """Delete marks the object "will be deleted"; Discard changes drops every staged change."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    assert "will be deleted" in _object(page, "search", name).inner_text()
    assert "Staged 1 object for deletion" in page.locator(ROOT + " .ea-messages").inner_text()
    seen = {}

    def answer(dialog):
        seen["message"] = dialog.message
        dialog.accept()
    page.once("dialog", answer)
    page.locator(ROOT + " .ea-discard").click()
    assert seen["message"] == "Discard the staged changes to 1 object? Nothing has been applied yet."
    assert "will be deleted" not in _object(page, "search", name).inner_text()
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    assert _acl(sandbox_client, "search", name)["app"] == "search"


def test_object_in_default_cannot_be_moved_or_deleted(open_view):
    """An object shipped in default/ is marked locked; its panel says why it cannot be moved or deleted."""
    page = _open(open_view, builtin=False)
    row = _object(page, "easyadmin", "role_management")
    assert row.locator(".ea-locked").count() == 1
    # Still draggable: dropping it on another app stages a copy instead.
    assert row.get_attribute("draggable") == "true"
    row.locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    assert panel.locator("#ea-app").is_disabled()
    assert "cannot be moved or deleted" in panel.inner_text()
    assert panel.locator('button[data-fid="panel-delete"]').is_disabled()
    # A view is not a conf stanza: it never names a local file.
    assert "local changes" not in row.locator(".ea-locked").get_attribute("title")


def test_a_locked_object_with_local_changes_names_the_file_that_holds_them(open_view, sandbox_client):
    """No delete is offered (Splunk refuses it and nothing removes only the local layer): the page says what to edit."""
    name = "instrumentation.anonymized.eventsByTime"
    obj = next((o for o in sandbox_client.request("GET", "/services/easyadmin/apps")["objects"]
                if (o["type"], o["app"], o["name"]) == ("savedsearch", "splunk_instrumentation", name)), None)
    if obj is None or not obj.get("local_file"):
        pytest.skip("the report is not shipped here, or has no local layer (the live test makes one)")
    page = _open(open_view)
    _filter(page, name)
    row = _object(page, "splunk_instrumentation", name)
    lock = row.locator(".ea-locked")
    assert "It has local changes" in lock.get_attribute("title")
    assert "etc/apps/splunk_instrumentation/local/savedsearches.conf" in lock.get_attribute("title")
    row.locator(".ea-object-name").click()
    expand_panel_sections(page)
    delete = page.locator(ROOT + ' .ea-panel button[data-fid="panel-delete"]')
    assert delete.is_disabled()
    assert "etc/apps/splunk_instrumentation/local/savedsearches.conf" in delete.get_attribute("title")
    assert "It has local changes" in delete.get_attribute("title")


def test_the_legend_says_how_local_changes_to_a_locked_object_go(open_view):
    """Visible text, since a badge's title is out of reach of the keyboard."""
    page = _open(open_view, builtin=False)
    page.locator(ROOT + " .ea-help summary").click()
    legend = page.locator(ROOT + " .ea-legend").inner_text()
    assert "An object with the lock ships in the app's default folder" in legend
    assert "Local changes to such an object can be removed only by editing its app's local file." in legend


def test_leaving_with_staged_changes_asks_first(open_view, macro):
    """The browser asks before a page with staged changes is left."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    seen = []

    def answer(dialog):
        seen.append(dialog.type)
        dialog.accept()
    page.on("dialog", answer)
    page.close(run_before_unload=True)
    page.wait_for_event("close")
    assert seen == ["beforeunload"]


def test_bulk_owner_change_is_staged_and_applied(open_view, macro, sandbox_client):
    """Edit permissions on ticked objects: typing only a new owner is enough to stage it for all of them."""
    first, second = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    for name in (first, second):
        _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="bulk-acl"]').click()
    stage = page.locator(ROOT + ' button[data-fid="bulk-stage"]')
    assert stage.is_disabled()   # nothing chosen yet
    page.locator(ROOT + ' input[data-fid="bulk-owner"]').fill("nobody")
    assert stage.is_enabled()
    stage.click()
    assert "Staged permission changes for 2 objects" in page.locator(ROOT + " .ea-messages").inner_text()
    assert "permissions changed" in _object(page, "search", first).inner_text()
    prompt = _apply(page)
    assert "change the permissions of 2 objects" in prompt
    assert _acl(sandbox_client, "search", first)["owner"] == "nobody"
    assert _acl(sandbox_client, "search", second)["owner"] == "nobody"


# ------------------------------------------------------------------- copying

@pytest.fixture
def cleanup_launcher_macros(sandbox_client):
    """Names of macros a test copies into launcher; deleted from there afterwards."""
    names = []
    yield names
    for name in names:
        try:
            sandbox_client.request("DELETE", "/servicesNS/nobody/launcher/admin/macros/%s" % q(name))
        except SplunkError:
            pass


def _shipped_search_macro(sandbox_client):
    """A macro that ships in the search app's default folder (cannot be moved)."""
    for e in sandbox_client.request("GET", "/servicesNS/nobody/search/admin/macros",
                                    {"count": 0, "search": "eai:acl.app=search"})["entry"]:
        if "move" not in (e.get("links") or {}) and e["acl"]["app"] == "search":
            return e["name"]
    pytest.skip("no shipped macro in the search app")


def test_dragging_a_default_object_stages_a_copy(open_view, sandbox_client, cleanup_launcher_macros, shot):
    """An object in a default folder cannot be moved, so dropping it on another app stages a copy."""
    name = _shipped_search_macro(sandbox_client)
    cleanup_launcher_macros.append(name)
    page = _open(open_view)
    _show_empty_apps(page)   # the switch would hide launcher's box while filtering
    _room_to_drag(page)
    _filter(page, name)
    source = _object(page, "search", name)
    assert source.get_attribute("draggable") == "true"
    source.drag_to(page.locator(ROOT + ' .ea-app[data-app="launcher"]'))
    text = page.locator(ROOT + " .ea-messages").inner_text()
    assert 'Staged a copy of 1 object into "Home" (launcher).' in text
    assert "Objects that cannot be moved (in a default folder" in text and "were copied instead." in text
    assert "copying to launcher" in _object(page, "search", name).inner_text()
    ghost = page.locator(ROOT + ' .ea-app[data-app="launcher"] .ea-ghost:has(.ea-object-name:text-is("%s"))' % name)
    assert ghost.count() == 1 and "copy from search" in ghost.inner_text()
    shot(page, "app_management_staged_copy")
    prompt = _apply(page)
    assert "copy 1 object into another app" in prompt
    copied = sandbox_client.request("GET", "/servicesNS/nobody/launcher/admin/macros/%s" % q(name))["entry"][0]
    assert copied["acl"]["app"] == "launcher"
    assert _object(page, "search", name).count() == 1   # the original is still there


def test_copy_from_the_selection_bar(open_view, macro, sandbox_client, cleanup_launcher_macros):
    """Ticking an object, choosing an app and pressing Copy stages a copy rather than a move."""
    name = macro()
    cleanup_launcher_macros.append(name)
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="copy-selected"]').click()
    assert "copying to launcher" in _object(page, "search", name).inner_text()
    _apply(page)
    assert _acl(sandbox_client, "launcher", name)["app"] == "launcher"
    assert _acl(sandbox_client, "search", name)["app"] == "search"


def test_copy_from_the_panel(open_view, macro, sandbox_client, cleanup_launcher_macros):
    """The panel's "Copy to app" stages a copy; "Do not copy" takes it back."""
    name = macro()
    cleanup_launcher_macros.append(name)
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    panel.locator("#ea-copy").select_option("launcher")
    assert "copying to launcher" in _object(page, "search", name).inner_text()
    panel.locator("#ea-copy").select_option("")
    assert "copying to" not in _object(page, "search", name).inner_text()
    panel.locator("#ea-copy").select_option("launcher")
    page.keyboard.press("Escape")
    _apply(page)
    assert _acl(sandbox_client, "launcher", name)["app"] == "launcher"


def test_copy_to_an_app_that_has_the_name_is_caught_when_staging(open_view, macro, sandbox_client,
                                                                   cleanup_launcher_macros):
    """Copying where the target app already has an object of that type and name is refused at once."""
    name = macro()
    cleanup_launcher_macros.append(name)
    sandbox_client.request("POST", "/servicesNS/nobody/launcher/admin/macros",
                           {"name": name, "definition": "index=_audit"})
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="copy-selected"]').click()
    assert "already has an object of the same type and name" in page.locator(ROOT + " .ea-messages").inner_text()
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_each_staged_change_can_be_discarded_on_its_own(open_view, macro, shot):
    """The x on a staged-change badge discards that change only; the object's other changes stay."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    # Stage two changes on one object: a move and a permission change.
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="move-selected"]').click()
    _object(page, "launcher", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + " .ea-panel #ea-sharing").select_option("global")
    page.keyboard.press("Escape")
    row = _object(page, "launcher", name)
    assert "moving from search" in row.inner_text() and "permissions changed" in row.inner_text()
    # With several badges the name keeps its width; the badges wrap instead.
    assert row.locator(".ea-object-name").evaluate("n => n.getBoundingClientRect().width") >= 140
    shot(page, "app_management_discard_one")

    move_x = row.locator('.ea-discard-one[data-kind="move"]')
    assert move_x.get_attribute("aria-label").startswith("Discard staged change: moving from search")
    move_x.click()
    back = _object(page, "search", name)
    assert "moving from" not in back.inner_text()
    assert "permissions changed" in back.inner_text()
    assert page.locator(ROOT + " .ea-apply").inner_text() == "Apply changes to 1 object"
    assert "Its other staged change is kept." in page.locator(ROOT + " .ea-messages").inner_text()
    # The keyboard stays on the object.
    assert page.evaluate("document.activeElement.getAttribute('data-fid')").startswith("open:")

    back.locator('.ea-discard-one[data-kind="acl"]').click()
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    # That was its last change, so the message does not claim others are kept.
    assert "other staged" not in page.locator(ROOT + " .ea-messages").inner_text()


def _stage_move_to_launcher(page, name):
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="move-selected"]').click()


def test_a_staged_move_stays_in_its_old_app_struck_through(open_view, macro, shot):
    """An object with a staged move is still listed in the app it is leaving, struck through
    and labelled, as a deletion is; the box it is going to shows the real row, not struck.
    The row is checked and drawn in both themes (the UX audit cannot stage a move)."""
    name = macro()
    page = _open(open_view)
    _stage_move_to_launcher(page, name)

    origin = _moving_out(page, "search", name)
    assert origin.count() == 1
    assert _object(page, "search", name).count() == 1   # the struck row is the only one there
    assert "moving to launcher" in origin.inner_text()
    assert origin.locator(".ea-select").count() == 0
    assert origin.get_attribute("draggable") is None
    assert "ea-changed" in origin.get_attribute("class")
    # The label's meaning is carried by its style too (lesson ux-label-meaning-needs-matching-style).
    _check_moving_out_row(origin)

    real = _object(page, "launcher", name)
    assert real.count() == 1 and "moving from search" in real.inner_text()
    assert not _struck(real)
    assert "ea-moving-out" not in real.get_attribute("class")
    # Counted once: in the box the object is going to.
    assert "and 1 object (" in page.locator(ROOT + " .ea-summary").inner_text()

    # The name opens the object's panel, as a staged copy's name does.
    origin.locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + " .ea-panel .ea-settings").wait_for()
    page.keyboard.press("Escape")
    shot(page, "app_management_staged_move_origin")
    # The audit cannot stage a move (its states only click, and the dev Splunk has no movable
    # object), so the other theme is drawn here: flip the class the page sets itself. Last step,
    # as any render() puts the page's own theme back.
    page.evaluate("root => root.classList.toggle('ea-dark')", page.locator(ROOT).element_handle())
    _check_moving_out_row(origin)
    shot(page, "app_management_staged_move_origin_other_theme")


def test_the_struck_row_discards_the_move(open_view, macro):
    """The x on the struck row drops the move only: the object is back in its app, other staged
    changes are kept, and the keyboard goes to the object's name."""
    name = macro()
    page = _open(open_view)
    _stage_move_to_launcher(page, name)
    # A second staged change on the same object, to prove it is kept.
    _object(page, "launcher", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + " .ea-panel #ea-sharing").select_option("global")
    page.keyboard.press("Escape")

    cross = _moving_out(page, "search", name).locator('.ea-discard-one[data-kind="move"]')
    assert cross.get_attribute("aria-label").startswith("Discard staged change: moving to launcher")
    cross.click()
    assert _moving_out(page, "search", name).count() == 0
    back = _object(page, "search", name)
    assert back.count() == 1 and _object(page, "launcher", name).count() == 0
    assert "moving from" not in back.inner_text()
    assert "permissions changed" in back.inner_text()
    assert not _struck(back)
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "open:" + \
        back.get_attribute("data-key")
    back.locator('.ea-discard-one[data-kind="acl"]').click()
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_select_all_skips_the_struck_row(open_view, macro):
    """Ticking an app's select-all does not select an object that is leaving it."""
    moving, staying = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    _object(page, "search", moving).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="move-selected"]').click()
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()
    assert _moving_out(page, "search", moving).count() == 1
    page.locator(ROOT + ' .ea-app[data-app="search"] .ea-select-app').check()
    assert _object(page, "search", staying).locator(".ea-select").is_checked()
    assert "1 object selected" in page.locator(ROOT + " .ea-selection").inner_text()
    assert _moving_out(page, "search", moving).locator(".ea-select").count() == 0


def test_a_staged_copy_can_be_discarded_from_its_dashed_row(open_view, macro):
    """The x on a staged copy's row in the target app drops the copy and nothing else."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="copy-selected"]').click()
    ghost = page.locator(ROOT + ' .ea-app[data-app="launcher"] .ea-ghost')
    assert ghost.count() == 1
    ghost.locator('.ea-discard-one[data-kind="copy"]').click()
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"] .ea-ghost').count() == 0
    assert "copying to" not in _object(page, "search", name).inner_text()
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def _clone_definition(client, name):
    entry = client.request("GET", "/servicesNS/nobody/search/admin/macros/%s" % q(name))["entry"][0]
    return entry["content"]["definition"], entry["acl"]["sharing"], entry["acl"]["app"]


def test_clone_from_the_panel_stages_numbered_copies_in_the_same_app(open_view, macro, sandbox_client, shot):
    """One click on Clone stages <name>_clone1 at once, a second click _clone2; Apply makes both."""
    name = macro(definition="index=_internal | head 3")
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    button = panel.locator('button[data-fid="panel-clone"]')
    assert button.is_enabled()
    assert '"%s_clone1"' % name in panel.inner_text()
    button.click()
    first = _object(page, "search", name + "_clone1")
    assert first.count() == 1 and "ea-ghost" in first.get_attribute("class")
    assert "clone of " + name in first.inner_text()
    # The keyboard stays on the button, and the help text moves on to the next free name.
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "panel-clone"
    assert '"%s_clone2"' % name in panel.inner_text()
    button.click()
    assert _object(page, "search", name + "_clone2").count() == 1
    assert "Staged: 2 clones" in panel.inner_text()
    shot(page, "clone staged in the panel")
    page.keyboard.press("Escape")
    prompt = _apply(page)
    assert "clone 2 objects" in prompt
    for clone in (name + "_clone1", name + "_clone2"):
        assert _clone_definition(sandbox_client, clone) == ("index=_internal | head 3", "app", "search"), clone
        row = _object(page, "search", clone)
        assert row.count() == 1 and "ea-ghost" not in row.get_attribute("class")
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_a_staged_clone_can_be_discarded_from_its_dashed_row(open_view, macro):
    """The x on a clone's row drops that clone and leaves nothing staged."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + ' .ea-panel button[data-fid="panel-clone"]').click()
    row = _object(page, "search", name + "_clone1")
    assert row.count() == 1
    row.locator('.ea-discard-one[data-kind="clone"]').click()
    assert _object(page, "search", name + "_clone1").count() == 0
    assert _object(page, "search", name).count() == 1
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_clone_of_a_macro_with_arguments_names_it_before_the_count(open_view, macro, sandbox_client):
    """m(1) is cloned as m_clone1(1), and a taken _clone1 is skipped."""
    name = macro(args="x", suffix="(1)")
    base = name[:-len("(1)")]
    sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros",
                           {"name": base + "_clone1(1)", "definition": "index=_internal", "args": "x"})
    page = _open(open_view)
    _filter(page, base)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + ' .ea-panel button[data-fid="panel-clone"]').click()
    assert _object(page, "search", base + "_clone2(1)").count() == 1
    page.keyboard.press("Escape")
    _apply(page)
    entry = sandbox_client.request("GET", "/servicesNS/nobody/search/admin/macros/%s" % q(base + "_clone2(1)"))["entry"][0]
    assert entry["content"]["args"] == "x"


def test_clone_is_unavailable_for_a_type_that_cannot_be_cloned(open_view, sandbox_client):
    """A tag or field extraction cannot be cloned in its own app: the button is disabled and says why."""
    document = sandbox_client.request("GET", "/services/easyadmin/apps")
    # A name with a quote would need escaping in the locator.
    source = next((o for o in document["objects"] if o["type"] in ("extraction", "tag") and not o["cloneable"]
                   and '"' not in o["name"]), None)
    if source is None:
        pytest.skip("this target has no tag or field extraction to look at")
    page = _open(open_view)
    _filter(page, source["name"])
    _object(page, source["app"], source["name"]).first.locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    assert panel.locator('button[data-fid="panel-clone"]').is_disabled()
    assert "cannot be cloned" in panel.inner_text()


@pytest.fixture
def knowledge(sandbox_client):
    """Create knowledge objects in search with easyadmin_ui_ names; delete exactly those afterwards.

    Each is deleted only from the app it was made in: a GET or DELETE under
    another app's namespace also reaches an object shared from elsewhere.
    """
    made = []

    def create(endpoint, args, name, app="search"):
        sandbox_client.request("POST", "/servicesNS/nobody/%s/%s" % (app, endpoint), args)
        made.append((app, endpoint, name))
        return name

    yield create
    for app, endpoint, name in reversed(made):
        for where in {app, "launcher"}:
            path = "/servicesNS/nobody/%s/%s/%s" % (where, endpoint, q(name))
            try:
                found = sandbox_client.request("GET", path)["entry"][0]
                if found["acl"]["app"] == where and "easyadmin_ui_" in name:
                    sandbox_client.request("DELETE", path)
            except SplunkError:
                pass


def test_a_field_extraction_is_copied_from_the_panel(open_view, knowledge, sandbox_client, shot):
    """Copy to app works for a props-based object: a dashed copy is staged and Apply creates it."""
    stamp = int(time.time() * 1000)
    stanza = "easyadmin_ui_st_%d" % stamp
    cls = "easyadmin_ui_%d" % stamp
    name = "%s : EXTRACT-%s" % (stanza, cls)
    knowledge("data/props/extractions", {"name": cls, "stanza": stanza, "type": "EXTRACT",
                                        "value": r"pq=(?<pq>\d+)"}, name)
    page = _open(open_view)
    _filter(page, cls)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    select = panel.locator('select[data-fid="panel-copy"]')
    assert not select.is_disabled()
    select.select_option("launcher")
    page.keyboard.press("Escape")
    ghost = _object(page, "launcher", name)
    assert ghost.count() == 1 and "copy from search" in ghost.inner_text()
    shot(page, "app_management_extraction_copy_staged")
    _apply(page)
    assert "Copied field extraction" in page.locator(ROOT + " .ea-message.ea-success").inner_text()
    copied = sandbox_client.request("GET", "/servicesNS/nobody/launcher/data/props/extractions/%s" % q(name))["entry"][0]
    assert copied["acl"]["app"] == "launcher" and copied["content"]["value"] == r"pq=(?<pq>\d+)"


def test_a_tag_shared_with_all_apps_says_why_it_cannot_be_copied(open_view, knowledge, sandbox_client):
    field = "easyadmin_ui_f%d" % int(time.time() * 1000)
    name = field + "=v"
    knowledge("saved/fvtags", {"name": name, "tag.0": "easyadmin_ui_t"}, name)
    sandbox_client.request("POST", "/servicesNS/nobody/search/saved/fvtags/%s/acl" % q(name),
                           {"sharing": "global", "owner": "nobody", "perms.read": "*", "perms.write": "admin"})
    page = _open(open_view)
    _filter(page, field)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    assert panel.locator('select[data-fid="panel-copy"]').is_disabled()
    assert "shared with all apps cannot be copied" in panel.inner_text()
    assert panel.locator('button[data-fid="panel-clone"]').is_disabled()


def test_a_navigation_menu_panel_says_a_menu_of_that_name_is_refused(open_view, knowledge):
    name = "easyadmin_ui_nav_%d" % int(time.time() * 1000)
    knowledge("data/ui/nav", {"name": name, "eai:data": '<nav><view name="search"/></nav>'}, name)
    page = _open(open_view)
    # A navigation menu is an administrator's type: not listed until it is ticked.
    page.locator(ROOT + ' button[data-fid="types-button"]').click()
    page.locator(ROOT + ' #ea-types-menu input[data-fid="type:nav"]').check()
    page.locator(ROOT + ' button[data-fid="types-button"]').click()   # close the menu
    page.locator(ROOT + " #ea-types-menu").wait_for(state="detached")
    _filter(page, "easyadmin_ui_nav_")
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    assert not panel.locator('select[data-fid="panel-copy"]').is_disabled()
    assert 'already has a menu of this name' in panel.inner_text()
    assert "cannot be cloned in their own app" in panel.inner_text()


def test_panel_shows_the_objects_own_settings_first(open_view, macro, shot):
    """The panel lists only the settings set in the object; inherited ones come on request."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    panel = page.locator(ROOT + " .ea-panel")
    panel.locator(".ea-settings").first.wait_for()
    assert "Settings set in this object" in panel.inner_text()
    names = [t.strip() for t in panel.locator(".ea-settings dt").all_inner_texts()]
    # The macro was created with only a definition (the badge text follows the name).
    assert len(names) == 1 and names[0].startswith("definition")
    assert panel.locator(".ea-setting-layer").inner_text() == "local"
    shot(page, "app_management_own_settings")
    show = panel.locator(".ea-show-all")
    assert show.get_attribute("aria-expanded") == "false"
    show.click()
    assert page.locator(ROOT + " .ea-panel .ea-settings").count() == 2
    # The full list (as splunkd reports it, inherited settings included) is longer.
    lists = page.locator(ROOT + " .ea-panel .ea-settings")
    assert lists.nth(1).locator("dt").count() > lists.nth(0).locator("dt").count()
    page.locator(ROOT + " .ea-panel .ea-show-all").click()
    assert page.locator(ROOT + " .ea-panel .ea-settings").count() == 1


@pytest.fixture
def cleanup_launcher_reports(sandbox_client):
    names = []
    yield names
    for name in names:
        try:
            sandbox_client.request("DELETE", "/servicesNS/nobody/launcher/saved/searches/%s" % q(name))
        except SplunkError:
            pass


def test_move_button_copies_what_cannot_be_moved(open_view, sandbox_client, cleanup_launcher_reports):
    """Move on an object that ships in a default folder stages a copy instead, and says so."""
    shipped = next(e["name"] for e in sandbox_client.request(
        "GET", "/servicesNS/nobody/search/saved/searches", {"count": 0, "search": "eai:acl.app=search"})["entry"]
        if e["acl"]["app"] == "search" and not e["acl"].get("removable"))
    cleanup_launcher_reports.append(shipped)
    page = _open(open_view)
    _filter(page, shipped)
    row = _object(page, "search", shipped)
    assert row.locator(".ea-locked").count() == 1
    row.locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="move-selected"]').click()
    text = page.locator(ROOT + " .ea-messages").inner_text()
    assert 'Staged a copy of 1 object into "Home" (launcher).' in text and "were copied instead" in text
    assert "copying to launcher" in _object(page, "search", shipped).inner_text()


# ------------------------------------------------------- creating and cloning
#
# Stage and discard only: applying a create would add a second app per run
# (and a restart to remove it). The live test covers Apply.

NEW_APP = "easyadmin_ui_newapp"
CLONE_APP = "easyadmin_ui_clone"


def _form(page):
    return page.locator(ROOT + " .ea-panel")


def _fill(page, field, value):
    page.locator(ROOT + ' .ea-panel input[data-fid="newapp-%s"]' % field).fill(value)


def _accept_dialogs(page):
    seen = []

    def answer(dialog):
        seen.append(dialog.message)
        dialog.accept()
    page.on("dialog", answer)
    return seen


def _stage_new_app(page):
    page.locator(ROOT + ' button[data-fid="new-app"]').click()
    _fill(page, "name", NEW_APP)
    _fill(page, "label", "UI Test New App")
    page.locator(ROOT + ' button[data-fid="newapp-stage"]').click()
    return page.locator(ROOT + ' .ea-app[data-app="%s"]' % NEW_APP)


def test_new_app_form_validates_before_it_stages(open_view, shot):
    """Stage stays disabled until the ID and label are acceptable; each refusal says why."""
    page = _open(open_view)
    page.locator(ROOT + ' button[data-fid="new-app"]').click()
    form = _form(page)
    stage = form.locator('button[data-fid="newapp-stage"]')
    assert form.locator("#ea-panel-title").inner_text() == "New app"
    # The defaults: version 1.0.0, the signed-in user as author, visible.
    assert form.locator('input[data-fid="newapp-version"]').input_value() == "1.0.0"
    assert form.locator('input[data-fid="newapp-author"]').input_value() != ""
    assert form.locator('input[data-fid="newapp-visible"]').is_checked()
    assert stage.is_disabled()

    _fill(page, "name", "search")
    assert "already exists" in form.locator("#ea-newapp-name-error").inner_text()
    _fill(page, "name", "SEARCH")   # compared ignoring case
    assert "already exists" in form.locator("#ea-newapp-name-error").inner_text()
    _fill(page, "name", "bad name")
    assert "Use letters" in form.locator("#ea-newapp-name-error").inner_text()
    assert form.locator('input[data-fid="newapp-name"]').get_attribute("aria-invalid") == "true"
    _fill(page, "name", NEW_APP)
    assert form.locator("#ea-newapp-name-error").inner_text() == ""
    _fill(page, "label", "abc")
    assert "5 to 80" in form.locator("#ea-newapp-label-error").inner_text()
    _fill(page, "label", "Splunk for Testing")
    assert "Splunk for" in form.locator("#ea-newapp-label-error").inner_text()
    assert stage.is_disabled()
    _fill(page, "label", "UI Test New App")
    _fill(page, "version", "1 2")
    assert "letters, digits" in form.locator("#ea-newapp-version-error").inner_text()
    assert stage.is_disabled()
    _fill(page, "version", "")      # empty means the default
    assert not stage.is_disabled()
    shot(page, "app_management_new_app_form")
    # Escape closes the form and nothing is staged.
    page.keyboard.press("Escape")
    assert page.locator(ROOT + " .ea-panel").count() == 0
    assert page.locator(ROOT + ' .ea-app[data-app="%s"]' % NEW_APP).count() == 0
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_a_new_app_is_staged_as_a_box_and_can_be_discarded(open_view, shot):
    page = _open(open_view)
    box = _stage_new_app(page)
    assert box.count() == 1 and "ea-app-new" in box.get_attribute("class")
    assert box.locator(".ea-app-title").inner_text() == "UI Test New App"
    assert "new app" in box.locator(".ea-app-meta").inner_text()
    assert page.locator(ROOT + " .ea-apply").inner_text() == "Apply changes to 1 app"
    assert page.locator(ROOT + " .ea-apply").is_enabled()
    assert "Staged a new app" in page.locator(ROOT + " .ea-messages").inner_text()
    # A new app holds nothing yet, so it has no Clone button.
    assert box.locator(".ea-clone").count() == 0
    # The app filter cannot hide a staged box.
    _app_filter(page, "zzz-no-such-app")
    assert page.locator(ROOT + ' .ea-app[data-app="%s"]' % NEW_APP).count() == 1
    _app_filter(page, "")
    shot(page, "app_management_new_app_staged")
    # Its x drops it; nothing was staged into it, so there is no confirmation.
    cross = box.locator(".ea-discard-app")
    assert cross.get_attribute("aria-label").startswith("Discard new app UI Test New App")
    cross.click()
    assert page.locator(ROOT + ' .ea-app[data-app="%s"]' % NEW_APP).count() == 0
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_discard_changes_drops_a_staged_app_and_its_id_is_taken_meanwhile(open_view):
    page = _open(open_view)
    _stage_new_app(page)
    # The staged app holds its ID: another app cannot be staged under it.
    page.locator(ROOT + ' button[data-fid="new-app"]').click()
    _fill(page, "name", NEW_APP.upper())
    assert "already exists" in page.locator(ROOT + " #ea-newapp-name-error").inner_text()
    page.keyboard.press("Escape")
    seen = _accept_dialogs(page)
    assert page.locator(ROOT + " .ea-discard").inner_text() == "Discard changes to 1 app"
    page.locator(ROOT + " .ea-discard").click()
    assert seen == ["Discard the staged changes to 1 app? Nothing has been applied yet."]
    assert page.locator(ROOT + ' .ea-app[data-app="%s"]' % NEW_APP).count() == 0


def test_a_staged_app_takes_copies_and_its_x_asks_first(open_view, macro):
    """The selection bar copies into the staged box; its x then asks, and drops the copies with it."""
    name = macro()
    page = _open(open_view)
    box = _stage_new_app(page)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option(NEW_APP)
    page.locator(ROOT + ' button[data-fid="copy-selected"]').click()
    ghost = box.locator(".ea-ghost")
    assert ghost.count() == 1 and ghost.locator(".ea-object-name").inner_text() == name
    assert page.locator(ROOT + " .ea-apply").inner_text() == "Apply changes to 1 app and 1 object"
    seen = _accept_dialogs(page)
    box.locator(".ea-discard-app").click()
    assert len(seen) == 1 and "1 object into it" in seen[0]
    assert page.locator(ROOT + ' .ea-app[data-app="%s"]' % NEW_APP).count() == 0
    assert "copying to" not in _object(page, "search", name).inner_text()
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_dropping_an_object_on_a_staged_app_stages_a_move(open_view, macro):
    name = macro()
    page = _open(open_view)
    box = _stage_new_app(page)
    _room_to_drag(page)
    _filter(page, name)
    _object(page, "search", name).drag_to(box)
    moved = _object(page, NEW_APP, name)
    assert moved.count() == 1 and "moving from search" in moved.inner_text()
    assert page.locator(ROOT + " .ea-apply").inner_text() == "Apply changes to 1 app and 1 object"


def test_clone_stages_a_copy_of_every_copyable_object_and_says_what_it_leaves_out(open_view, macro, sandbox_client, shot):
    name = macro()
    page = _open(open_view)
    source_label = page.locator(ROOT + ' .ea-app[data-app="search"] .ea-app-title').inner_text()
    clone = page.locator(ROOT + ' button[data-fid="clone:search"]')
    assert clone.get_attribute("aria-label").startswith("Clone app " + source_label)
    clone.click()
    form = _form(page)
    assert form.locator("#ea-panel-title").inner_text() == "Clone " + source_label
    assert form.locator('input[data-fid="newapp-name"]').input_value() == "search_copy"
    assert form.locator('input[data-fid="newapp-label"]').input_value() == source_label + " (copy)"
    assert form.locator('input[data-fid="newapp-version"]').input_value() == "1.0.0"
    assert not form.locator('button[data-fid="newapp-stage"]').is_disabled()
    # The ID must be free: an existing one is refused here, not at Apply.
    _fill(page, "name", "launcher")
    assert "already exists" in form.locator("#ea-newapp-name-error").inner_text()
    assert form.locator('button[data-fid="newapp-stage"]').is_disabled()
    _fill(page, "name", CLONE_APP)
    page.locator(ROOT + ' button[data-fid="newapp-stage"]').click()

    box = page.locator(ROOT + ' .ea-app[data-app="%s"]' % CLONE_APP)
    assert "clone of " + source_label in box.locator(".ea-app-meta").inner_text()
    # Its rows are dashed copies of the search app's, the new macro among them.
    ghosts = box.locator(".ea-ghost")
    total = ghosts.count()
    assert total >= 1
    assert box.locator('.ea-ghost .ea-object-name:text-is("%s")' % name).count() == 1
    assert "copy from search" in ghosts.first.inner_text()
    message = page.locator(ROOT + " .ea-messages").inner_text()
    assert "Staged a copy of" in message and 'from "%s"' % source_label in message
    # The template's own menu is kept; what splunkd still cannot copy (alert actions, global tags)
    # is listed only when the search app has any.
    model = sandbox_client.request("GET", "/services/easyadmin/apps")["objects"]
    uncopyable = [o for o in model if o["app"] == "search" and not o["copyable"]]
    assert ("Left out, because splunkd cannot copy them:" in message) == bool(uncopyable)
    has_default_nav = any(o["type"] == "nav" and o["name"] == "default" and o["app"] == "search" for o in model)
    assert ('keeps the template\'s own navigation menu "default"' in message) == has_default_nav
    shot(page, "app_management_clone_staged")

    # One copy can be dropped on its own; the rest stay.
    box.locator('.ea-ghost:has(.ea-object-name:text-is("%s")) .ea-discard-one' % name).click()
    assert box.locator(".ea-ghost").count() == total - 1
    assert box.locator('.ea-ghost .ea-object-name:text-is("%s")' % name).count() == 0
    assert "copying to" not in _object(page, "search", name).inner_text()
    # The box's x takes the remaining copies with it, after asking.
    seen = _accept_dialogs(page)
    box.locator(".ea-discard-app").click()
    assert len(seen) == 1 and CLONE_APP in seen[0]
    assert page.locator(ROOT + ' .ea-app[data-app="%s"]' % CLONE_APP).count() == 0
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def _staged_clone_of_search(page):
    """Stage a clone of search (common types) and return its box."""
    page.locator(ROOT + ' button[data-fid="clone:search"]').click()
    _fill(page, "name", CLONE_APP)
    page.locator(ROOT + ' button[data-fid="newapp-stage"]').click()
    return page.locator(ROOT + ' .ea-app[data-app="%s"]' % CLONE_APP)


def _copy_count(page):
    """The number of objects the Apply button says it will touch."""
    text = page.locator(ROOT + " .ea-apply").inner_text()
    return int(re.search(r"and (\d+) objects?", text).group(1))


def test_a_clone_box_counts_its_staged_copies_and_those_the_filters_hide(open_view, macro, shot):
    """A clone's header says "0 objects, N staged", not a bare "0 objects"; copies the Types menu
    or the name filter keep out of the list are counted at the foot of the box."""
    name = macro()
    page = _open(open_view)
    box = _staged_clone_of_search(page)
    meta = box.locator(".ea-app-meta")
    total = _copy_count(page)   # every copyable object, whatever the filters show
    listed = box.locator(".ea-ghost").count()
    assert listed >= 1
    assert "0 objects, %d staged" % listed in meta.inner_text()
    assert not re.search(r"\b0 objects(?!,)", meta.inner_text())
    note = box.locator(".ea-hidden-staged")
    if total > listed:
        hidden = total - listed
        assert note.inner_text() == "%s hidden by the filters." % (
            "1 staged copy is" if hidden == 1 else "%d staged copies are" % hidden)
    else:
        assert note.count() == 0
    shot(page, "app_management_clone_counts")

    # All types: nothing is hidden, so every copy is listed and the note goes.
    page.locator(ROOT + ' button[data-fid="types-button"]').click()
    page.locator(ROOT + ' button[data-fid="types-1"]').click()
    page.keyboard.press("Escape")
    assert box.locator(".ea-ghost").count() == total
    assert "0 objects, %d staged" % total in meta.inner_text()
    assert box.locator(".ea-hidden-staged").count() == 0

    # A name filter lists the one matching copy and counts the rest as hidden.
    _filter(page, name)
    assert box.locator(".ea-ghost").count() == 1
    assert "0 matches, 1 staged" in meta.inner_text()
    assert box.locator(".ea-hidden-staged").inner_text() == "%s hidden by the filters." % (
        "1 staged copy is" if total - 1 == 1 else "%d staged copies are" % (total - 1))
    # The name filter hides every other copy, so this shot always shows the note.
    shot(page, "app_management_clone_hidden_note")

    seen = _accept_dialogs(page)
    box.locator(".ea-discard-app").click()
    assert len(seen) == 1
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_a_box_with_only_hidden_staged_copies_stays_on_show(open_view, macro, cleanup_launcher_macros):
    """The app filter does not hide a box that has staged copies the Types menu keeps out of its list."""
    name = macro()
    cleanup_launcher_macros.append(name)
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="copy-selected"]').click()
    assert "copying to launcher" in _object(page, "search", name).inner_text()
    # A ticked object stays listed whatever the filters say (#358): untick it before the Types menu hides it.
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()
    _filter(page, "")

    page.locator(ROOT + ' button[data-fid="types-button"]').click()
    page.locator(ROOT + ' input[data-fid="type:macro"]').uncheck()
    page.keyboard.press("Escape")
    _app_filter(page, "search")
    box = page.locator(ROOT + ' .ea-app[data-app="launcher"]')
    assert box.count() == 1
    assert box.locator(".ea-hidden-staged").inner_text() == "1 staged copy is hidden by the filters."
    assert ", 1 staged" not in box.locator(".ea-app-meta").inner_text()
    assert box.locator(".ea-ghost").count() == 0

    seen = _accept_dialogs(page)
    page.locator(ROOT + ' button[data-fid="discard"]').click()
    assert len(seen) == 1
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def _stage(page, name, button, target=None):
    """Select the object called ``name`` in search, optionally pick a target app, click ``button``."""
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    if target:
        page.locator(ROOT + " .ea-move-target").select_option(target)
    page.locator(ROOT + ' button[data-fid="%s"]' % button).click()
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()


def _macros_listed(page, shown):
    """Tick or untick "macro" in the Types menu, so the staged macros are shown or hidden."""
    page.locator(ROOT + ' button[data-fid="types-button"]').click()
    box = page.locator(ROOT + ' input[data-fid="type:macro"]')
    box.check() if shown else box.uncheck()
    page.keyboard.press("Escape")


def test_hidden_staged_moves_and_deletions_are_counted_too(open_view, macro, cleanup_launcher_macros):
    """A move is counted in the box it goes to, a deletion in the box the object is in, when the
    Types menu keeps the object out of the list; both are said alongside a hidden copy."""
    moved, deleted, copied = macro(), macro(), macro()
    cleanup_launcher_macros.extend([moved, copied])
    page = _open(open_view)

    _stage(page, moved, "move-selected", "launcher")
    _stage(page, deleted, "delete-selected")
    assert "will be deleted" in _object(page, "search", deleted).inner_text()
    _filter(page, "")
    assert "moving from search" in page.locator(ROOT + " .ea-app[data-app='launcher']").inner_text()

    _macros_listed(page, False)
    launcher = page.locator(ROOT + ' .ea-app[data-app="launcher"]')
    search = page.locator(ROOT + ' .ea-app[data-app="search"]')
    assert launcher.locator(".ea-hidden-staged").inner_text() == "1 staged move is hidden by the filters."
    # The move is counted where it goes and where it leaves, as the deletion is where it is.
    assert search.locator(".ea-hidden-staged").inner_text() == \
        "1 staged move away and 1 staged deletion are hidden by the filters."
    assert moved not in launcher.inner_text()
    assert moved not in search.inner_text()

    # A copy into the same box is said in the same line.
    _macros_listed(page, True)
    _stage(page, copied, "copy-selected", "launcher")
    _filter(page, "")
    _macros_listed(page, False)
    assert launcher.locator(".ea-hidden-staged").inner_text() == \
        "1 staged copy and 1 staged move are hidden by the filters."
    assert search.locator(".ea-hidden-staged").inner_text() == \
        "1 staged move away and 1 staged deletion are hidden by the filters."

    seen = _accept_dialogs(page)
    page.locator(ROOT + ' button[data-fid="discard"]').click()
    assert len(seen) == 1
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    assert page.locator(ROOT + " .ea-hidden-staged").count() == 0


def test_hidden_staged_moves_away_are_counted_alone_and_in_the_plural(open_view, macro, cleanup_launcher_macros):
    """The note names a hidden move away on its own, singular and plural, with the verb agreeing;
    the box the objects go to counts the same moves as "moves" (exact text: the plural contains
    the singular's words)."""
    first, second = macro(), macro()
    cleanup_launcher_macros.extend([first, second])
    page = _open(open_view)
    launcher = page.locator(ROOT + ' .ea-app[data-app="launcher"]')
    search = page.locator(ROOT + ' .ea-app[data-app="search"]')

    _stage(page, first, "move-selected", "launcher")
    _filter(page, "")
    _macros_listed(page, False)
    assert search.locator(".ea-hidden-staged").inner_text() == "1 staged move away is hidden by the filters."
    assert launcher.locator(".ea-hidden-staged").inner_text() == "1 staged move is hidden by the filters."

    _macros_listed(page, True)
    _stage(page, second, "move-selected", "launcher")
    _filter(page, "")
    _macros_listed(page, False)
    assert search.locator(".ea-hidden-staged").inner_text() == "2 staged moves away are hidden by the filters."
    assert launcher.locator(".ea-hidden-staged").inner_text() == "2 staged moves are hidden by the filters."

    seen = _accept_dialogs(page)
    page.locator(ROOT + ' button[data-fid="discard"]').click()
    assert len(seen) == 1
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    assert page.locator(ROOT + " .ea-hidden-staged").count() == 0


def _focused(page):
    """The focused element's data-fid and the app box it is in."""
    return page.evaluate("""() => { const a = document.activeElement;
        const box = a && a.closest ? a.closest('.ea-app') : null;
        return [a && a.getAttribute ? a.getAttribute('data-fid') : null,
                box ? box.getAttribute('data-app') : null]; }""")


def test_the_struck_row_keeps_the_keyboard_when_the_filter_redraws(open_view, macro):
    """The struck row's name has its own focus id (moving:<key>), distinct from the real row's in
    the box the object goes to; focus on it comes back to it after the filter redraws the grid
    and after the panel it opened is closed with Escape."""
    name = macro()
    page = _open(open_view)
    _stage_move_to_launcher(page, name)
    origin = _moving_out(page, "search", name)
    fid = "moving:" + origin.get_attribute("data-key")
    narrower = name[:-1]

    # Typing the filter and moving focus in one call, so the pause cannot run out between them;
    # the keys hold characters a raw attribute selector may not accept, hence the equality test.
    page.evaluate("""([root, text, fid]) => {
        const input = document.querySelector(root + ' .ea-filter');
        input.value = text;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        const button = Array.from(document.querySelectorAll(root + ' [data-fid]'))
            .find(b => b.getAttribute('data-fid') === fid);
        button.focus();
    }""", [ROOT, narrower, fid])
    _wait_drawn(page, "data-filter", narrower)
    assert _focused(page) == [fid, "search"]

    # A second redraw by another path: the panel opened from the struck name returns to it.
    origin = _moving_out(page, "search", name)
    origin.locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + " .ea-panel .ea-settings").wait_for()
    page.keyboard.press("Escape")
    page.wait_for_function(
        "fid => { const a = document.activeElement; return !!a && a.getAttribute('data-fid') === fid; }",
        arg=fid)
    assert _focused(page) == [fid, "search"]

    seen = _accept_dialogs(page)
    page.locator(ROOT + ' button[data-fid="discard"]').click()
    assert len(seen) == 1
    assert page.locator(ROOT + " .ea-apply").is_disabled()


# ------------------------------------------- the panel and the page buttons

TOOLBAR_BUTTONS = ("new-app", "reload", "discard", "apply")
PANEL = ROOT + " .ea-panel"


def _uncovered(page, fid):
    """'ok' when the toolbar button is inside the window and a click at its centre would hit it."""
    return page.evaluate("""([root, fid]) => {
        const b = document.querySelector(root + ' button[data-fid="' + fid + '"]');
        if (!b) { return 'missing'; }
        // Opening an object scrolls the page to its row; what matters is whether
        // the panel covers the button, not where the page happens to be scrolled.
        b.scrollIntoView({ block: 'nearest' });
        const r = b.getBoundingClientRect();
        if (r.left < 0 || r.top < 0 || r.right > window.innerWidth || r.bottom > window.innerHeight) {
            return 'outside the window';
        }
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        if (hit && (hit === b || b.contains(hit))) { return 'ok'; }
        // Whatever the panel holds at that spot (a field, a button) is what is hit, not the panel's own box.
        const inPanel = hit && hit.closest('.ea-panel') ? ' (inside ea-panel)' : '';
        return 'covered by ' + (hit ? hit.className : 'nothing') + inPanel;
    }""", [ROOT, fid])


def _open_object_panel(page, name):
    _filter(page, name)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(PANEL + " .ea-settings").first.wait_for()
    return page.locator(PANEL)


def _idle(page):
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")
    page.wait_for_selector(READY)


class _Dialogs:
    """Records every dialog and answers it with ``accept`` (change it between clicks)."""

    def __init__(self, page, accept=True):
        self.accept = accept
        self.seen = []
        page.on("dialog", self._answer)

    def _answer(self, dialog):
        self.seen.append(dialog.message)
        if self.accept:
            dialog.accept()
        else:
            dialog.dismiss()


def test_toolbar_buttons_stay_uncovered_while_a_panel_is_open(open_view, macro, shot):
    """Object details, Edit permissions, New app and Clone leave New app, Reload, Discard and Apply in view."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()   # a staged change enables Discard and Apply
    assert page.locator(ROOT + " .ea-apply").is_enabled()
    opened = {
        "details": lambda: _object(page, "search", name).locator(".ea-object-name").click(),
        "permissions": lambda: page.locator(ROOT + ' button[data-fid="bulk-acl"]').click(),
        "new app": lambda: page.locator(ROOT + ' button[data-fid="new-app"]').click(),
        "clone": lambda: page.locator(ROOT + ' button[data-fid="clone:search"]').click(),
    }
    for label, open_it in opened.items():
        open_it()
        page.locator(PANEL).wait_for()
        for fid in TOOLBAR_BUTTONS:
            assert _uncovered(page, fid) == "ok", (label, fid, _uncovered(page, fid))
        if label == "details":
            shot(page, "app_management_panel_toolbar")
        page.locator(PANEL + ' button[data-fid="panel-close"]').click()
        assert page.locator(PANEL).count() == 0


def test_reload_with_an_untouched_panel_closes_it_without_asking(open_view, macro):
    name = macro()
    page = _open(open_view)
    _open_object_panel(page, name)
    dialogs = _Dialogs(page)
    page.locator(ROOT + ' button[data-fid="reload"]').click(timeout=5000)
    assert page.locator(PANEL).count() == 0
    _idle(page)
    assert dialogs.seen == []


def test_apply_with_a_panel_open_applies_and_closes_it(open_view, macro, sandbox_client):
    name = macro()
    page = _open(open_view)
    panel = _open_object_panel(page, name)
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit | head 1")
    panel.locator('button[data-fid="setting-stage:definition"]').click()
    assert page.locator(PANEL).count() == 1   # still open: nobody closed it
    dialogs = _Dialogs(page)
    page.locator(ROOT + " .ea-apply").click(timeout=5000)
    page.wait_for_selector(ROOT + " .ea-message.ea-success, " + ROOT + " .ea-message.ea-error")
    _idle(page)
    assert len(dialogs.seen) == 1 and "Apply changes to" in dialogs.seen[0], dialogs.seen
    assert page.locator(PANEL).count() == 0
    content = sandbox_client.request("GET", "/servicesNS/nobody/search/admin/macros/%s" % q(name))["entry"][0]["content"]
    assert content["definition"] == "index=_audit | head 1"


def test_an_unstaged_setting_edit_is_asked_about_and_kept_if_declined(open_view, macro):
    name = macro()
    page = _open(open_view)
    panel = _open_object_panel(page, name)
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit")
    dialogs = _Dialogs(page, accept=False)
    page.locator(ROOT + ' button[data-fid="reload"]').click(timeout=5000)
    assert dialogs.seen == ['Discard your edit to the setting "definition" of search macro "%s" and continue? '
                            'It is not staged yet.' % name]
    assert page.locator(PANEL).count() == 1
    assert page.locator("#ea-edit-value").input_value() == "index=_audit"
    assert page.locator(ROOT + " .ea-busy").count() == 0
    dialogs.accept = True
    page.locator(ROOT + ' button[data-fid="reload"]').click(timeout=5000)
    assert page.locator(PANEL).count() == 0
    _idle(page)
    panel = _open_object_panel(page, name)
    assert panel.locator("#ea-edit-value").count() == 0   # the editor did not come back


def test_a_half_typed_new_setting_counts_as_typing(open_view, macro):
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()   # one change staged elsewhere
    panel = _open_object_panel(page, name)
    panel.locator("#ea-add-name").fill("errormsg")
    dialogs = _Dialogs(page)
    page.locator(ROOT + ' button[data-fid="discard"]').click(timeout=5000)
    assert dialogs.seen == ['Discard the staged changes to 1 object and the new setting "errormsg" of search macro '
                            '"%s"? Nothing has been applied yet.' % name]
    assert page.locator(PANEL).count() == 0
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    panel = _open_object_panel(page, name)
    assert panel.locator("#ea-add-name").input_value() == ""


def test_new_app_with_a_half_filled_form_asks_then_opens_a_fresh_form(open_view):
    page = _open(open_view)
    page.locator(ROOT + ' button[data-fid="new-app"]').click()
    _fill(page, "name", NEW_APP)
    dialogs = _Dialogs(page, accept=False)
    page.locator(ROOT + ' button[data-fid="new-app"]').click(timeout=5000)
    assert dialogs.seen == ['Discard what you typed in the New app form and continue? It is not staged yet.']
    assert page.locator(PANEL + ' input[data-fid="newapp-name"]').input_value() == NEW_APP
    dialogs.accept = True
    page.locator(ROOT + ' button[data-fid="new-app"]').click(timeout=5000)
    assert page.locator(PANEL + ' input[data-fid="newapp-name"]').input_value() == ""
    assert page.locator(PANEL + " #ea-panel-title").inner_text() == "New app"


def test_untouched_clone_form_and_bulk_choices(open_view, macro):
    name = macro()
    page = _open(open_view)
    dialogs = _Dialogs(page)
    page.locator(ROOT + ' button[data-fid="clone:search"]').click()
    assert page.locator(PANEL + ' input[data-fid="newapp-name"]').input_value() == "search_copy"
    page.locator(ROOT + ' button[data-fid="reload"]').click(timeout=5000)   # pre-filled values are not typing
    assert dialogs.seen == [] and page.locator(PANEL).count() == 0
    _idle(page)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="bulk-acl"]').click()
    page.locator(PANEL + " #ea-sharing").select_option("global")
    page.locator(ROOT + ' button[data-fid="reload"]').click(timeout=5000)
    assert dialogs.seen == ['Discard the permissions you chose for 1 selected object and continue? '
                            'They are not staged yet.']
    assert page.locator(PANEL).count() == 0


def test_discard_changes_with_typing_declined_keeps_both(open_view, macro):
    """One question names the staged changes and the typing; declining keeps both."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    panel = _open_object_panel(page, name)
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit")
    dialogs = _Dialogs(page, accept=False)
    page.locator(ROOT + ' button[data-fid="discard"]').click(timeout=5000)
    assert dialogs.seen == ['Discard the staged changes to 1 object and your edit to the setting "definition" of '
                            'search macro "%s"? Nothing has been applied yet.' % name]
    assert page.locator(PANEL).count() == 1
    assert page.locator("#ea-edit-value").input_value() == "index=_audit"
    assert page.locator(ROOT + " .ea-apply").is_enabled()
    assert "will be deleted" in _object(page, "search", name).inner_text()


def test_a_changed_clone_form_is_named_in_the_prompt(open_view):
    page = _open(open_view)
    label = page.locator(ROOT + ' .ea-app[data-app="search"] .ea-app-title').inner_text()
    shown = '"%s" (search)' % label if label != "search" else '"search"'
    page.locator(ROOT + ' button[data-fid="clone:search"]').click()
    _fill(page, "name", CLONE_APP)
    dialogs = _Dialogs(page, accept=False)
    page.locator(ROOT + ' button[data-fid="reload"]').click(timeout=5000)
    assert dialogs.seen == ['Discard what you typed in the form to clone %s and continue? '
                            'It is not staged yet.' % shown]
    assert page.locator(PANEL).count() == 1
    assert page.locator(PANEL + ' input[data-fid="newapp-name"]').input_value() == CLONE_APP


def test_an_edit_and_a_new_setting_are_both_named(open_view, macro):
    name = macro()
    page = _open(open_view)
    panel = _open_object_panel(page, name)
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit")
    panel.locator("#ea-add-name").fill("errormsg")
    dialogs = _Dialogs(page, accept=False)
    page.locator(ROOT + ' button[data-fid="reload"]').click(timeout=5000)
    assert dialogs.seen == ['Discard your edit to the setting "definition" and the new setting "errormsg" of '
                            'search macro "%s" and continue? They are not staged yet.' % name]
    assert page.locator(PANEL).count() == 1


def test_discard_changes_with_an_untouched_panel_asks_once(open_view, macro):
    """Regression guard for the combined prompt: no typing, so it names the staged changes only."""
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    _open_object_panel(page, name)
    dialogs = _Dialogs(page)
    page.locator(ROOT + ' button[data-fid="discard"]').click(timeout=5000)
    assert dialogs.seen == ['Discard the staged changes to 1 object? Nothing has been applied yet.']
    assert page.locator(PANEL).count() == 0
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_an_untouched_permissions_panel_closes_without_asking(open_view, macro):
    """Edit permissions opened and left alone (or a choice made and undone) is not typing."""
    name = macro()
    page = _open(open_view)
    dialogs = _Dialogs(page)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    # 1. Opened, nothing touched: New app closes it and opens its own form, no question.
    page.locator(ROOT + ' button[data-fid="bulk-acl"]').click()
    assert page.locator(PANEL + " #ea-panel-title").inner_text() == "Permissions for 1 selected object"
    page.locator(ROOT + ' button[data-fid="new-app"]').click(timeout=5000)
    assert dialogs.seen == []
    assert page.locator(PANEL + " #ea-panel-title").inner_text() == "New app"
    page.keyboard.press("Escape")
    # 2. A sharing choice made and put back to "Leave unchanged" is not typing either.
    page.locator(ROOT + ' button[data-fid="bulk-acl"]').click()
    assert page.locator(PANEL + " #ea-panel-title").inner_text() == "Permissions for 1 selected object"
    page.locator(PANEL + " #ea-sharing").select_option("global")
    page.locator(PANEL + " #ea-sharing").select_option("")
    page.locator(ROOT + ' button[data-fid="reload"]').click(timeout=5000)
    assert dialogs.seen == [] and page.locator(PANEL).count() == 0
    _idle(page)


# Keep in step with the @media (min-width) in easyadmin_apps.css.
NARROW_BREAKPOINT = 700


def _stage_a_deletion(page, name):
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    assert page.locator(ROOT + " .ea-apply").is_enabled()


def test_a_narrow_window_lets_the_panel_cover_the_toolbar(open_view, macro, shot):
    """Below the breakpoint nothing is reserved for a panel: it covers the toolbar, as before 1.7.1,
    and the buttons are reachable again once it is closed."""
    name = macro()
    page = _open(open_view)
    _stage_a_deletion(page, name)
    page.set_viewport_size({"width": NARROW_BREAKPOINT - 100, "height": 900})
    parts = (".ea-toolbar", ".ea-selection")
    padding = "e => getComputedStyle(e).paddingRight"
    before = {part: page.locator(ROOT + " " + part).first.evaluate(padding) for part in parts}
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(PANEL).wait_for()
    # Checked first: whether Apply is hit by the panel also depends on how the buttons wrap.
    # The bars have a padding of their own, so compare with the panel closed, not with 0.
    for part in parts:
        now = page.locator(ROOT + " " + part).first.evaluate(padding)
        assert now == before[part], (part, now, before[part])
    covered = _uncovered(page, "apply")
    assert covered.startswith("covered by") and "ea-panel" in covered, covered
    shot(page, "app_management_panel_narrow_window")
    page.keyboard.press("Escape")
    page.locator(PANEL).wait_for(state="detached")
    assert _uncovered(page, "apply") == "ok"


def test_a_panel_just_above_the_breakpoint_still_reserves_room_for_itself(open_view, macro):
    """Just above the breakpoint the toolbar and the selection bar still keep clear of the panel.
    (The buttons themselves only all fit from about 1150px: measured, and left for a later change.)"""
    name = macro()
    page = _open(open_view)
    _stage_a_deletion(page, name)
    page.set_viewport_size({"width": NARROW_BREAKPOINT + 60, "height": 900})
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(PANEL).wait_for()
    for part in (".ea-toolbar", ".ea-selection"):
        padding = page.locator(ROOT + " " + part).first.evaluate("e => getComputedStyle(e).paddingRight")
        assert padding == "456px", (part, padding)


def test_a_box_far_down_the_page_lists_its_objects_once_scrolled_to(open_view, page):
    """With 3,000 rows or more the boxes below the first screen are drawn lazily
    (content-visibility); scrolling to the last one shows its rows, and a click on a row name opens
    the panel. A small page keeps every box rendered."""
    import json

    def stub(route):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        if route.request.method != "GET" or "name" in query:
            route.continue_()
            return
        response = route.fetch()
        document = response.json()
        template = next(o for o in document["objects"] if o["type"] == "macro" or o["type"] == "savedsearch")
        app_template = next(a for a in document["apps"] if a.get("target") and not a.get("builtin"))
        for i in range(120):
            name = "zz_scroll_app_%03d" % i
            app = dict(app_template, name=name, label="ZZ scroll app %03d" % i, builtin=False, target=True)
            document["apps"].append(app)
            for j in range(30):
                obj = json.loads(json.dumps(template))
                obj.update(name="scroll_obj_%03d_%d" % (i, j), app=name,
                           key="%s|scroll|%s|%d" % (obj["type"], name, j))
                if isinstance(obj.get("acl"), dict):
                    obj["acl"]["app"] = name
                document["objects"].append(obj)
        route.fulfill(response=response, body=json.dumps(document),
                      headers={**response.headers, "content-type": "application/json"})

    page.route("**/services/easyadmin/apps?**", stub)
    open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + ' input[data-fid="hide-empty"]').uncheck()
    assert page.locator(ROOT + " .ea-grid.ea-grid-large").count() == 1
    last = page.locator(ROOT + ' .ea-app[data-app="zz_scroll_app_119"]')
    last.scroll_into_view_if_needed()
    row = last.locator(".ea-object-name:text-is(\"scroll_obj_119_29\")")
    row.wait_for(state="visible")
    assert last.locator(".ea-object").count() == 30
    row.click()
    page.wait_for_selector(ROOT + " #ea-panel-title")
    assert "scroll_obj_119_29" in page.locator(ROOT + " #ea-panel-title").inner_text()


# ------------------------------------------------- an app's own permissions
#
# fillcontinuous is a repo app, so the sandbox snapshots its permissions around
# each test; the one test that applies a change records the original first.

PERMS_APP = "fillcontinuous"


def _app_acl(client, app=PERMS_APP):
    return client.request("GET", "/services/apps/local/%s" % q(app))["entry"][0]["acl"]


def _names(value):
    if not value:
        return set()
    return {value} if isinstance(value, str) else set(value)


def _open_app_permissions(page, app=PERMS_APP):
    """Show every app (the box may have no objects), open its Permissions... panel, return the panel."""
    _show_empty_apps(page)
    page.locator(ROOT + ' [data-fid="perms:%s"]' % app).click()
    panel = page.locator(ROOT + " .ea-panel")
    panel.wait_for()
    return panel


def _staged_text(page, app=PERMS_APP):
    return page.locator(ROOT + ' .ea-app[data-app="%s"] .ea-app-meta' % app).inner_text()


def test_app_permissions_panel_shows_the_apps_roles_and_sharing(open_view, sandbox_client, shot):
    """The panel opens from the app's title and shows what Apps > Manage Apps > Permissions shows."""
    acl = _app_acl(sandbox_client)
    page = _open(open_view, builtin=False)
    panel = _open_app_permissions(page)
    assert panel.locator("h2").inner_text() == "Permissions of " + page.locator(
        ROOT + ' .ea-app[data-app="%s"] .ea-app-title' % PERMS_APP).inner_text()
    assert "Sharing for config-file-only objects" in panel.locator("legend").inner_text()
    labels = panel.locator(".ea-app-sharing label").all_inner_texts()
    assert [t.strip().split(" (")[0] for t in labels] == ["This app only", "All apps"]
    assert "All apps (system)" in labels[1]
    expected = "global" if acl["sharing"] == "global" else "app"
    assert panel.locator('[data-fid="appperms-sharing:%s"]' % expected).is_checked()
    perms = acl.get("perms") or {}
    for kind in ("read", "write"):
        for role in _names(perms.get(kind)):
            # A role the target does not have (sc_admin) is still listed, so a save keeps it.
            assert panel.locator('[data-fid="appperms-%s:%s"]' % (kind, role)).is_checked(), (kind, role)
    # Everyone comes first, as in Splunk's own page.
    assert panel.locator("tbody tr").first.locator("th").inner_text() == "Everyone (*)"
    assert panel.locator(".ea-badge-changed").count() == 0
    shot(page, "app_management_app_permissions")


def test_app_permission_change_is_staged_with_a_badge_and_can_be_discarded(open_view, macro, sandbox_client):
    """A tick stages at once; the box says so in the same style as an object, and the x undoes it."""
    acl = _app_acl(sandbox_client)
    writers = _names((acl.get("perms") or {}).get("write"))
    name = macro()   # before the page loads, which lists it
    page = _open(open_view)
    # An object's staged change, to compare the badge with.
    _filter(page, name)
    _object(page, "search", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + " .ea-panel #ea-sharing").select_option("global")
    object_badge = _object(page, "search", name).locator(".ea-badge-changed").first
    wanted = ["color", "backgroundColor", "borderTopColor", "fontSize", "fontWeight"]
    js = "e => { const s = getComputedStyle(e); return %s.map(k => s[k]); }" % wanted
    object_style = object_badge.evaluate(js)
    page.keyboard.press("Escape")
    _filter(page, "")

    panel = _open_app_permissions(page)
    tick = panel.locator('[data-fid="appperms-write:power"]')
    tick.set_checked("power" not in writers)
    assert "Staged: permissions changed" in panel.inner_text()
    page.keyboard.press("Escape")
    assert page.locator(ROOT + " .ea-panel").count() == 0
    assert "permissions changed" in _staged_text(page)
    assert "the permissions of 1 app" in page.locator(ROOT + " .ea-apply").inner_text()
    badge = page.locator(ROOT + ' .ea-app[data-app="%s"] .ea-badge-changed' % PERMS_APP)
    assert badge.evaluate(js) == object_style
    # An app with staged permissions stays on show, though it lists no object here and the switch hides such apps.
    page.locator(HIDE).check()
    assert badge.count() == 1
    page.locator(HIDE).uncheck()
    assert badge.locator("button").get_attribute("aria-label") == (
        "Discard staged change: permissions changed (%s)" % page.locator(
            ROOT + ' .ea-app[data-app="%s"] .ea-app-title' % PERMS_APP).inner_text())

    badge.locator("button").click()
    assert "permissions changed" not in _staged_text(page)
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "perms:" + PERMS_APP
    # Only the object's change is left, and nothing was written.
    assert "the permissions of" not in page.locator(ROOT + " .ea-apply").inner_text()
    assert _app_acl(sandbox_client) == acl


def test_apply_confirmation_names_each_app_and_warns_when_no_role_reads_it(open_view, sandbox_client):
    """Removing every read role is allowed, but the confirmation says so; declining writes nothing."""
    acl = _app_acl(sandbox_client)
    page = _open(open_view, builtin=False)
    panel = _open_app_permissions(page)
    ticked = panel.locator('input[data-fid^="appperms-read:"]:checked')
    while ticked.count():
        # A fresh locator each time: a tick stages at once and the panel is drawn again.
        ticked.first.click()
    assert "No role will be able to read this app." in panel.inner_text()
    page.keyboard.press("Escape")
    seen = {}

    def answer(dialog):
        seen["message"] = dialog.message
        dialog.dismiss()
    page.once("dialog", answer)
    page.locator(ROOT + " .ea-apply").click()
    message = seen["message"]
    assert "change the permissions of 1 app:" in message and PERMS_APP in message
    assert "No role will have read access to" in message
    # Declined: still staged, nothing written.
    assert "permissions changed" in _staged_text(page)
    assert _app_acl(sandbox_client) == acl


def test_app_permission_change_applies_and_is_read_back(open_view, sandbox, sandbox_client):
    """Apply writes the staged roles to splunkd, and the badge goes."""
    sandbox.set_app_permissions(PERMS_APP)   # records the original, restored at the end of the test
    acl = _app_acl(sandbox_client)
    writers = _names((acl.get("perms") or {}).get("write"))
    page = _open(open_view, builtin=False)
    panel = _open_app_permissions(page)
    panel.locator('[data-fid="appperms-write:power"]').set_checked("power" not in writers)
    page.keyboard.press("Escape")
    prompt = _apply(page)
    assert "change the permissions of 1 app" in prompt and "No role will have read access" not in prompt
    after = _app_acl(sandbox_client)
    assert _names(after["perms"]["write"]) == (writers - {"power"} if "power" in writers else writers | {"power"})
    assert _names(after["perms"]["read"]) == _names((acl.get("perms") or {}).get("read"))
    assert after["sharing"] == acl["sharing"] and after["owner"] == acl["owner"]
    assert 'Changed the permissions of the app "%s".' % PERMS_APP in page.locator(ROOT + " .ea-messages").inner_text()
    _show_empty_apps(page)
    assert "permissions changed" not in _staged_text(page)
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_built_in_apps_offer_permissions_only_when_shown(open_view):
    """launcher is built in: its box, and so its Permissions... button, show only with the tick box."""
    page = _open(open_view, builtin=False)
    _show_empty_apps(page)
    assert page.locator(ROOT + ' .ea-app[data-app="launcher"]').count() == 0
    page.locator(ROOT + ' input[data-fid="builtin"]').check()
    page.wait_for_selector(ROOT + ' .ea-app[data-app="launcher"]')
    assert page.locator(ROOT + ' [data-fid="perms:launcher"]').count() == 1
    # Never on etc/system, which is not an app.
    assert page.locator(ROOT + ' [data-fid="perms:system"]').count() == 0


def _names_in(page, app):
    """The names in an app's box, top to bottom."""
    return page.locator('%s .ea-app[data-app="%s"] .ea-objects .ea-object-name' % (ROOT, app)).all_inner_texts()


def test_staged_rows_are_listed_first_in_their_boxes(open_view, macro, sandbox_client, cleanup_launcher_macros, shot):
    """Staged rows (a copy, a move, a deletion, a clone) sit at the top of their box, in the
    box's usual order; discarding one puts its row back in its place (item 143)."""
    own = "easyadmin_ui_%d" % int(time.time() * 1000)   # made first, so it sorts first in launcher
    sandbox_client.request("POST", "/servicesNS/nobody/launcher/admin/macros",
                           {"name": own, "definition": "index=_internal"})
    cleanup_launcher_macros.append(own)
    a, b, c, d, e = [macro() for _ in range(5)]
    page = _open(open_view)

    _stage(page, b, "copy-selected", "launcher")
    _stage(page, c, "move-selected", "launcher")
    _stage(page, e, "delete-selected")
    _filter(page, a)
    _object(page, "search", a).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + ' .ea-panel button[data-fid="panel-clone"]').click()
    page.keyboard.press("Escape")
    _filter(page, "easyadmin_ui_")

    assert _names_in(page, "search") == [b, c, e, a + "_clone1", a, d]
    assert _names_in(page, "launcher") == [b, c, own]
    for app in ("search", "launcher"):
        changed = page.locator('%s .ea-app[data-app="%s"] .ea-objects .ea-object' % (ROOT, app)).evaluate_all(
            "rows => rows.map(r => r.classList.contains('ea-changed'))")
        assert changed == sorted(changed, reverse=True), (app, changed)   # one block of staged rows, then the rest

    _object(page, "search", e).locator('.ea-discard-one[data-kind="del"]').click()
    assert _names_in(page, "search") == [b, c, a + "_clone1", a, d, e]
    shot(page, "app_management_staged_first")


# ------------------------------------------- the Table view (item 187)

TABLE = ROOT + " table.ea-objtable"
VIEW_TABLE = ROOT + ' button[data-fid="view:table"]'
VIEW_BOXES = ROOT + ' button[data-fid="view:boxes"]'


def _to_table(page, wait=TABLE):
    page.locator(VIEW_TABLE).click()
    page.wait_for_selector(wait)


def _row(page, name):
    """The table row of the object called exactly ``name`` (never one whose badge holds the text)."""
    return page.locator('%s tr.ea-row:has(.ea-object-name:text-is("%s"))' % (TABLE, name))


def _row_names(page):
    return page.locator(TABLE + " tr.ea-row .ea-object-name").all_inner_texts()


def _app_label(page, app):
    return page.locator('%s .ea-app[data-app="%s"] .ea-app-title' % (ROOT, app)).inner_text()


def test_table_view_shows_an_object_with_its_columns_and_opens_its_panel(open_view, macro, sandbox_client, shot):
    name = macro()
    page = _open(open_view)
    label = _app_label(page, "search")
    _filter(page, name)
    assert page.locator(VIEW_BOXES).get_attribute("aria-pressed") == "true"
    _to_table(page)
    assert page.locator(VIEW_TABLE).get_attribute("aria-pressed") == "true"
    assert page.locator(VIEW_BOXES).get_attribute("aria-pressed") == "false"
    assert page.locator(READY).count() == 0
    row = _row(page, name)
    assert row.count() == 1
    cells = [c.strip() for c in row.locator("th, td").all_inner_texts()]
    assert cells[0] == "", "the first cell is the tick box"
    assert cells[1] == name and cells[2] == "Search macro"
    assert cells[3].startswith(label)
    acl = _acl(sandbox_client, "search", name)
    assert cells[4] == acl["owner"]
    assert cells[5] == {"user": "Private", "app": "This app", "global": "All apps"}[acl["sharing"]]
    assert cells[6] == "default"
    heads = [t.strip() for t in page.locator(TABLE + " thead th").all_inner_texts()]
    assert [h.rstrip("\u25b2\u25bc").strip() for h in heads] == \
        ["", "Name", "Type", "App", "Owner", "Sharing", "State"]
    assert heads[1].endswith("\u25b2"), "the sorted column shows its direction"
    assert page.locator(TABLE + " thead th").first.locator("button").count() == 0, "the tick column does not sort"
    assert "Showing 1 app and 1 object" in _summary_sentence(page)
    shot(page, "app_management_table")
    row.locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + " .ea-panel .ea-settings").wait_for()
    assert page.locator(ROOT + " #ea-panel-title").inner_text() == name
    page.keyboard.press("Escape")
    # Back to the boxes: the same object is a row of its app's box.
    page.locator(VIEW_BOXES).click()
    page.wait_for_selector(READY)
    assert _object(page, "search", name).count() == 1


def test_table_sorts_by_owner_and_says_so_to_screen_readers(open_view, macro, sandbox_client):
    first, second = macro(), macro()
    # Made by the signed-in user; the second is handed to "nobody", which sorts after it.
    sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros/%s/acl" % q(second),
                           {"sharing": "app", "owner": "nobody", "perms.read": "*", "perms.write": "admin"})
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    _to_table(page)
    assert _row_names(page) == sorted([first, second])
    sort_owner = page.locator(ROOT + ' button[data-fid="sort:owner"]')
    sort_owner.click()
    # The signed-in user's before "nobody": the re-owned one comes last, ascending.
    assert _row_names(page) == [first, second]
    assert page.locator(TABLE + " th[aria-sort]").count() == 1
    assert page.locator(TABLE + " th[aria-sort]").get_attribute("aria-sort") == "ascending"
    sort_owner.click()
    assert _row_names(page) == [second, first]
    assert page.locator(TABLE + " th[aria-sort]").get_attribute("aria-sort") == "descending"
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "sort:owner"
    _wait_status(page, "Sorted by Owner, descending.")
    # The sort survives a filter change, and another column starts ascending.
    _filter(page, second)
    assert _row_names(page) == [second]
    page.locator(ROOT + ' button[data-fid="sort:name"]').click()
    assert page.locator(TABLE).get_attribute("data-sort") == "name:asc"


def test_table_shows_staged_badges_and_their_x_discards(open_view, macro):
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    _to_table(page)
    row = _row(page, name)
    assert "will be deleted" in row.inner_text()
    assert "line-through" in row.locator(".ea-object-name").evaluate("n => getComputedStyle(n).textDecorationLine")
    assert "ea-changed" in row.get_attribute("class")
    # The selection made in Boxes stays, its bar still acts on it, and the row's tick shows it.
    assert "1 object selected" in _bar_text(page)
    assert row.locator(".ea-select").is_checked()
    row.locator('.ea-discard-one[data-kind="del"]').click()
    row = _row(page, name)
    assert row.count() == 1 and "will be deleted" not in row.inner_text()
    assert row.locator("td").last.inner_text().strip() == "default"
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "open:" + \
        row.locator(".ea-object-name").get_attribute("data-fid").split(":", 1)[1]
    assert page.locator(ROOT + " .ea-apply").is_disabled()


def test_table_shows_a_staged_move_at_its_destination_and_a_clone_as_its_own_row(open_view, macro):
    name = macro()
    page = _open(open_view)
    _stage_move_to_launcher(page, name)
    _filter(page, name)
    _object(page, "launcher", name).locator(".ea-object-name").click()
    expand_panel_sections(page)
    page.locator(ROOT + ' .ea-panel button[data-fid="panel-clone"]').click()
    page.keyboard.press("Escape")
    launcher_label = _app_label(page, "launcher")   # read from the boxes, before the table replaces them
    _to_table(page)
    moved = _row(page, name)
    assert moved.count() == 1, "a staged move is one row, in the app it is going to"
    cells = [c.strip() for c in moved.locator("th, td").all_inner_texts()]
    assert cells[3].startswith(launcher_label) and "moving from search" in cells[6]
    clone = _row(page, name + "_clone1")
    assert clone.count() == 1
    cells = [c.strip() for c in clone.locator("th, td").all_inner_texts()]
    assert cells[4] == "—" and cells[5] == "—" and cells[6].startswith("clone of " + name)
    assert clone.locator("td").nth(3).get_attribute("title") == "Set by Splunk when the clone is made"
    assert clone.locator(".ea-select").count() == 0 and cells[0] == "", "a clone is not an object yet: no tick"
    assert "ea-ghost" in clone.get_attribute("class")
    assert clone.locator(".ea-object-name").evaluate("n => getComputedStyle(n).fontStyle") == "italic"
    # The clone's unknown owner and sharing sort after every known one, in both columns (its owner
    # sorted first while its sharing sorted last).
    for column in ("owner", "sharing"):
        page.locator(ROOT + ' button[data-fid="sort:%s"]' % column).click()
        page.wait_for_selector('%s[data-sort="%s:asc"]' % (TABLE, column))
        assert _row_names(page) == [name, name + "_clone1"], column
    clone.locator('.ea-discard-one[data-kind="clone"]').click()
    assert _row(page, name + "_clone1").count() == 0
    assert _row(page, name).count() == 1


def test_table_ticks_select_rows_and_the_header_selects_what_is_shown(open_view, macro, shot):
    first, second = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    _to_table(page)
    header = page.locator(TABLE + " .ea-select-shown")
    one = _row(page, first).locator(".ea-select")
    two = _row(page, second).locator(".ea-select")
    assert header.get_attribute("aria-label") == "Select all 2 objects shown"
    assert header.evaluate("n => !n.checked && !n.indeterminate") is True
    assert "Tick objects to move" in page.locator(ROOT + " .ea-selection").inner_text()
    _watch_redraws(page)
    one.focus()
    page.keyboard.press("Space")
    assert _bar_text(page) == "1 object selected"
    assert header.evaluate("n => n.indeterminate && !n.checked") is True
    assert _same_focus(page, one), "a tick keeps the keyboard where it was"
    # Keyboard: the header's box, ticked with Space, ticks the rest of the rows shown.
    header.focus()
    page.keyboard.press("Space")
    assert _bar_text(page) == "2 objects selected"
    assert one.is_checked() and two.is_checked()
    assert header.evaluate("n => n.checked && !n.indeterminate") is True
    assert _redraws(page)["grids"] == 0, "a tick redraws nothing but the bar"
    shot(page, "app_management_table_ticked")
    # The bar acts from the table: the panel for both, then a copy staged for both.
    page.locator(ROOT + ' button[data-fid="bulk-acl"]').click()
    assert page.locator(ROOT + " #ea-panel-title").inner_text() == "Permissions for 2 selected objects"
    page.keyboard.press("Escape")
    page.locator(ROOT + " .ea-move-target").select_option("launcher")
    page.locator(ROOT + ' button[data-fid="copy-selected"]').click()
    assert "copying to" in _row(page, first).inner_text() and "copying to" in _row(page, second).inner_text()
    # Both ticks are still there, and the same selection is what Boxes shows.
    page.locator(VIEW_BOXES).click()
    page.wait_for_selector(READY)
    assert _object(page, "search", first).locator(".ea-select").is_checked()
    assert page.locator(ROOT + ' .ea-app[data-app="search"] .ea-select-app').evaluate(
        "n => n.checked && !n.indeterminate") is True
    _to_table(page)
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()
    assert page.locator(TABLE + " .ea-select:checked").count() == 0
    assert header.evaluate("n => !n.checked && !n.indeterminate") is True
    # Cleared, then the header ticks only what the filter leaves on show.
    _filter(page, second)
    header.check()
    assert _bar_text(page) == "1 object selected"
    _filter(page, "easyadmin_ui_")
    assert _row(page, second).locator(".ea-select").is_checked()
    assert not _row(page, first).locator(".ea-select").is_checked()
    assert header.evaluate("n => n.indeterminate && !n.checked") is True


def test_ticked_objects_stay_listed_when_the_filters_would_hide_them(open_view, macro, shot):
    first, second = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    _to_table(page)
    page.locator(TABLE + " .ea-select-shown").check()
    assert _bar_text(page) == "2 objects selected"
    assert "listed only" not in page.locator(ROOT + " .ea-summary").inner_text()
    # Narrowing to one object: the other is ticked, so it stays listed, and the count line says why.
    _filter(page, second)
    assert _row_names(page) == sorted([first, second])
    assert _bar_text(page) == "2 objects selected", "nothing is out of sight, so the bar has no note"
    assert "1 object is listed only because it is selected." in page.locator(ROOT + " .ea-summary").inner_text()
    # The count line is part of what the filter announces.
    _wait_status(page, _summary_sentence(page) + " 1 object is listed only because it is selected.")
    shot(page, "app_management_ticked_object_stays_listed")
    # The same in Boxes, and with the app filter hiding the app the objects are in: the app stays on show and
    # lists just the ticked objects.
    page.locator(VIEW_BOXES).click()
    page.wait_for_selector(READY)
    assert _object(page, "search", first).count() == 1 and _object(page, "search", second).count() == 1
    _app_filter(page, "launcher")
    assert page.locator(ROOT + ' .ea-app[data-app="search"] .ea-select').count() == 2
    expect(page.locator(ROOT + ' .ea-app[data-app="search"] .ea-app-meta')).to_contain_text("2 selected")
    assert _bar_text(page) == "2 objects selected"
    _wait_status(page, _summary_sentence(page) + " 2 objects are listed only because they are selected.")
    # Unticking leaves the row where it is until the next redraw, then it goes.
    _object(page, "search", first).locator(".ea-select").uncheck()
    assert _object(page, "search", first).count() == 1
    _app_filter(page, "")
    _filter(page, second)
    assert _object(page, "search", first).count() == 0 and _object(page, "search", second).count() == 1


SELECTED_ONLY = ROOT + ' input[data-fid="selected-only"]'
FILTER_BOXES = [".ea-filter", ".ea-app-filter", ".ea-types-button", ".ea-owner-filter", ".ea-sharing-filter",
                ".ea-state-filter", 'input[data-fid="builtin"]', 'input[data-fid="hide-empty"]']


def test_show_selected_only_lists_the_ticked_objects_and_comes_back(open_view, macro, shot):
    ticked, other = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    expect(page.locator(SELECTED_ONLY)).to_have_count(0)   # nothing selected: no switch
    _object(page, "search", ticked).locator(".ea-select").check()
    expect(page.locator(SELECTED_ONLY)).to_have_count(1)
    assert not page.locator(SELECTED_ONLY).is_checked()
    _filter(page, other)   # "ticked" does not match, and stays listed
    assert _object(page, "search", ticked).count() == 1
    page.locator(SELECTED_ONLY).focus()
    page.keyboard.press("Space")
    expect(page.locator(ROOT + " .ea-summary")).to_have_text(
        'Showing only the selected objects: 1 object in 1 app. Turn off "Show selected only" to use the filters again.')
    assert page.locator(ROOT + " .ea-object").count() == 1 and _object(page, "search", other).count() == 0
    assert _same_focus(page, page.locator(SELECTED_ONLY)), "the switch keeps the keyboard"
    _wait_status(page, 'Showing only the selected objects: 1 object in 1 app. Turn off "Show selected only" to use '
                       'the filters again.')
    for selector in FILTER_BOXES:
        expect(page.locator(ROOT + " " + selector)).to_be_disabled()
    assert page.locator(ROOT + " .ea-filter").input_value() == other, "the filters keep their values"
    assert page.locator(ROOT + " .ea-filter").get_attribute("title") == 'Turn off "Show selected only" to use this filter.'
    assert _contrast(page.locator(ROOT + " .ea-filter")) >= 4.5, "a disabled filter is still readable"
    shot(page, "app_management_show_selected_only")
    # Apps that are not drawn (launcher has no ticked object) still take a drop, from the "Hidden apps" area.
    assert _object(page, "launcher", ticked).count() == 0
    _drag_to_hidden_app(page, _object(page, "search", ticked), "launcher")
    expect(_object(page, "launcher", ticked)).to_have_count(1)
    assert "moving from search" in _object(page, "launcher", ticked).inner_text()
    # The other theme: flip the class the page sets itself.
    page.evaluate("root => root.classList.toggle('ea-dark')", page.locator(ROOT).element_handle())
    assert _contrast(page.locator(ROOT + " .ea-filter")) >= 4.5
    shot(page, "app_management_show_selected_only_other_theme")
    page.evaluate("root => root.classList.toggle('ea-dark')", page.locator(ROOT).element_handle())
    # Off again: the filtered list is back, with the ticked object still listed beside what matches.
    page.locator(SELECTED_ONLY).uncheck()
    for selector in FILTER_BOXES:
        expect(page.locator(ROOT + " " + selector)).to_be_enabled()
    assert _object(page, "search", other).count() == 1 and _object(page, "search", ticked).count() == 1


def test_show_selected_only_turns_itself_off_after_the_last_untick_without_losing_the_next_click(
        open_view, macro):
    other = macro()
    page = _open(open_view)
    _filter(page, other)
    _object(page, "search", other).locator(".ea-select").check()
    page.locator(SELECTED_ONLY).check()
    expect(page.locator(SELECTED_ONLY)).to_be_checked()
    # Untick the last object with the mouse, then press a toolbar control straight away: the redraw that
    # ends the switch must not move it from under the pointer.
    _watch_redraws(page)
    _object(page, "search", other).locator(".ea-select").uncheck()
    expect(page.locator(SELECTED_ONLY)).to_have_count(0)
    expect(page.locator(ROOT + " .ea-filter")).to_be_enabled()
    assert page.evaluate("() => document.activeElement.getAttribute('data-fid')").startswith("sel:"), \
        "its row is drawn again, so the keyboard stays on its box"
    assert page.locator(ROOT + " .ea-selection").inner_text().startswith("Tick objects to move")
    assert page.locator(ROOT + " .ea-filter").input_value() == other
    page.locator(VIEW_TABLE).click()
    page.wait_for_selector(TABLE)
    # Clear selection ends it too, from the Table.
    _row(page, other).locator(".ea-select").check()
    page.locator(SELECTED_ONLY).check()
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()
    expect(page.locator(SELECTED_ONLY)).to_have_count(0)
    expect(page.locator(ROOT + " .ea-filter")).to_be_enabled()
    assert _row(page, other).count() == 1


def test_show_selected_only_in_the_table_says_so_when_over_a_thousand_are_selected(open_view, macro, page, shot):
    macro()
    _stub_many_macros(page, 1003)
    _open(open_view)
    _filter(page, "zz_cap_obj_")
    page.locator(VIEW_BOXES).click()
    page.wait_for_selector(READY)
    page.locator(ROOT + ' .ea-app[data-app="search"] .ea-select-app').check()
    expect(page.locator(ROOT + " .ea-selection strong")).to_have_text("1003 objects selected")
    _to_table(page)
    expect(page.locator(ROOT + " .ea-selection strong")).to_have_text("1003 objects selected (3 not shown in the table)")
    page.locator(SELECTED_ONLY).check()
    expect(page.locator(ROOT + " .ea-table-wrap .ea-message")).to_have_text(
        "Showing the first 1000 of 1003 selected objects; sort by another column, or the other way, to see the rest.")
    expect(page.locator(ROOT + " .ea-selection strong")).to_have_text("1003 objects selected (3 not shown in the table)")
    shot(page, "app_management_show_selected_only_past_cap")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_show_selected_only_passes_the_accessibility_scan_in_both_themes(open_view, macro, theme):
    name = macro()
    page = open_view(APP, VIEW, theme=theme, ready=READY)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(SELECTED_ONLY).check()
    expect(page.locator(ROOT + " .ea-filter")).to_be_disabled()
    assert_accessible(page, APP, VIEW, "apps-selected-only-%s" % theme)


def _stub_many_macros(page, count):
    """Add ``count`` macros in search to the model, past the table's 1000-row cap.

    They do not exist on the target: never Apply in a test that uses this.
    """
    import json

    def stub(route):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        if route.request.method != "GET" or "name" in query:
            route.continue_()
            return
        response = route.fetch()
        document = response.json()
        template = next(o for o in document["objects"] if o["type"] == "macro")
        for i in range(count):
            obj = json.loads(json.dumps(template))
            obj.update(name="zz_cap_obj_%04d" % i, app="search", key="macro|cap|%d" % i)
            document["objects"].append(obj)
        route.fulfill(response=response, body=json.dumps(document),
                      headers={**response.headers, "content-type": "application/json"})

    page.route("**/services/easyadmin/apps?**", stub)


def test_the_bar_says_how_many_selected_objects_are_past_the_table_cap(open_view, macro, page, shot):
    macro()   # the template the stubbed objects are copied from
    _stub_many_macros(page, 1003)
    _open(open_view)
    _filter(page, "zz_cap_obj_")
    _to_table(page)
    page.locator(TABLE + " .ea-select-shown").check()
    assert _bar_text(page) == "1000 objects selected"
    # Reversed, the three that were not drawn come first and three ticked ones fall past the cap.
    page.locator(TABLE + ' button[data-fid="sort:name"]').click()
    expect(page.locator(ROOT + " .ea-selection strong")).to_have_text(
        "1000 objects selected (3 not shown in the table)")
    _wait_status(page, "Sorted by Name, descending. 1000 objects selected (3 not shown in the table).")
    assert _row(page, "zz_cap_obj_1002").count() == 1 and _row(page, "zz_cap_obj_0000").count() == 0
    expect(page.locator(ROOT + " .ea-table-wrap .ea-message")).to_contain_text(
        "Showing the first 1000 of 1003 objects")
    shot(page, "app_management_bar_past_cap")
    # The other theme: flip the class the page sets itself, as the table's theme test does.
    page.evaluate("root => root.classList.toggle('ea-dark')", page.locator(ROOT).element_handle())
    assert _contrast(page.locator(ROOT + " .ea-selection strong")) >= 4.5
    shot(page, "app_management_bar_past_cap_other_theme")
    # Narrowed to what fits the table, every ticked one is drawn again and the note goes.
    _filter(page, "zz_cap_obj_0")
    expect(page.locator(ROOT + " .ea-selection strong")).to_have_text("1000 objects selected")
    _filter(page, "zz_cap_obj_")
    expect(page.locator(ROOT + " .ea-selection strong")).to_have_text(
        "1000 objects selected (3 not shown in the table)")
    # Boxes draws every object, so there is nothing to say.
    page.locator(VIEW_BOXES).click()
    page.wait_for_selector(READY)
    expect(page.locator(ROOT + " .ea-selection strong")).to_have_text("1000 objects selected")


def test_table_keeps_the_filters_and_redraws_after_a_pause(open_view, macro):
    first, second = macro(), macro()
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    _to_table(page)
    assert _row_names(page) == sorted([first, second])
    _watch_redraws(page)
    field = page.locator(ROOT + " .ea-filter")
    field.click()
    page.keyboard.press("ControlOrMeta+a")   # replace what the field holds
    field.press_sequentially(second, delay=40)
    _wait_drawn(page, "data-filter", second)
    assert _row_names(page) == [second]
    assert page.locator(TABLE).count() == 1
    classes, value, caret = _focus_state(page)
    assert "ea-filter" in classes.split() and value == second and caret == len(second)
    assert _redraws(page) == {"grids": 1, "bars": 0}
    # Nothing matches: the page says so and draws no empty table.
    _filter(page, "no_such_object_zz")
    assert page.locator(TABLE).count() == 0
    assert "No objects match the filter" in page.locator(ROOT + " .ea-grid-wrap").inner_text()


def test_the_view_is_not_kept_across_page_loads(open_view):
    page = _open(open_view)
    _to_table(page)
    page.reload()
    page.wait_for_selector(READY)
    assert page.locator(VIEW_BOXES).get_attribute("aria-pressed") == "true"
    assert page.locator(TABLE).count() == 0


def test_table_hides_staged_changes_the_filters_hide_and_says_how_many(open_view, macro):
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    # A ticked object stays listed whatever the filters say (#358): untick it so the filter can hide it.
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()
    _filter(page, "no_such_object_zz")
    _to_table(page, wait=ROOT + " .ea-table-wrap")   # the staged app stays on show, with no row to list
    assert page.locator(TABLE).count() == 0
    assert "1 staged deletion is hidden by the filters." in page.locator(ROOT + " .ea-grid-wrap").inner_text()


def _check_table_theme(page, name):
    row = _row(page, name)
    # A checkbox has no text to measure: it must be on show, in both themes.
    expect(row.locator(".ea-select")).to_be_visible()
    expect(page.locator(TABLE + " .ea-select-shown")).to_be_visible()
    for locator in (page.locator(TABLE + ' button[data-fid="sort:name"]'), row.locator(".ea-object-name"),
                    row.locator("td").last.locator(".ea-muted, .ea-badge").first,
                    row.locator(".ea-share")):
        assert _contrast(locator) >= 4.5
    # The sorted header's arrow is a character, not colour alone.
    assert row.locator(".ea-share").inner_text() == "This app"


def test_table_is_readable_in_both_themes(open_view, macro, shot):
    name = macro()
    page = _open(open_view)
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="delete-selected"]').click()
    _to_table(page)
    _filter(page, "easyadmin_ui_")
    # A staged row, and (after Discard) a plain one.
    row = _row(page, name)
    assert _contrast(row.locator(".ea-badge-changed").first) >= 4.5
    assert _contrast(row.locator(".ea-object-name")) >= 4.5
    shot(page, "app_management_table_staged")
    row.locator('.ea-discard-one[data-kind="del"]').click()
    _check_table_theme(page, name)
    shot(page, "app_management_table_page_theme")
    # The other theme: flip the class the page sets itself (the saved preference wins over ?theme=).
    page.evaluate("root => root.classList.toggle('ea-dark')", page.locator(ROOT).element_handle())
    _check_table_theme(page, name)
    shot(page, "app_management_table_other_theme")


SCROLL = ROOT + " .ea-table-scroll"


def test_table_rows_scroll_under_a_header_that_stays_in_view(open_view, shot):
    # Every object of every app (built-in ones included): far more rows than one screen.
    page = _open(open_view)
    _to_table(page)
    box = page.locator(SCROLL)
    assert box.evaluate("e => e.scrollHeight > e.clientHeight + 200"), "the premise: the rows overflow the box"
    box.evaluate("e => { e.scrollTop = 400; }")
    # The header row is drawn at the top of the box, over the rows that scrolled under it.
    gap = box.evaluate("e => e.querySelector('thead').getBoundingClientRect().top - e.getBoundingClientRect().top")
    assert abs(gap) <= 2, gap
    shot(page, "app_management_table_scrolled")
    # A row below the header, opened and closed: the full redraw keeps the box where it was.
    # A handle, not a selector: an object's key holds NUL separators, which a selector cannot.
    name = box.evaluate_handle("""e => {
        const head = e.querySelector('thead').getBoundingClientRect().bottom;
        return [...e.querySelectorAll('tbody .ea-object-name')]
            .find(n => n.getBoundingClientRect().top > head + 10);
    }""").as_element()
    fid = name.get_attribute("data-fid")
    name.click()
    expand_panel_sections(page)
    page.locator(ROOT + " .ea-panel .ea-settings").first.wait_for()
    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.querySelector('#easyadmin-apps .ea-panel .ea-settings')")
    assert abs(box.evaluate("e => e.scrollTop") - 400) <= 2
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == fid
    # A new order starts at its first row.
    page.locator(ROOT + ' button[data-fid="sort:owner"]').click()
    page.wait_for_selector(TABLE + '[data-sort="owner:asc"]')
    assert box.evaluate("e => e.scrollTop") == 0


# ------------------------------------------- the legend: samples and "How this page works" (item 176)

HELP = ROOT + " details.ea-help"


def test_the_help_is_closed_at_first_opens_from_the_keyboard_and_survives_a_redraw(open_view, macro):
    name = macro()
    page = _open(open_view)
    assert page.locator(HELP).count() == 1 and page.locator(HELP).get_attribute("open") is None
    assert page.locator(ROOT + " .ea-key .ea-key-label").all_inner_texts() == [
        "Locked: ships in default", "Staged: not applied yet"]
    assert page.locator(ROOT + " .ea-legend-types li").count() > 0
    assert "Local changes to such an object" not in page.locator(ROOT + " .ea-legend").inner_text()
    page.locator(HELP + " summary").focus()
    page.keyboard.press("Enter")
    page.locator(HELP + "[open]").wait_for()
    # Ticking an object redraws the page: the help stays open and keeps the keyboard focus.
    _filter(page, name)
    _object(page, "search", name).locator(".ea-select").check()
    assert page.locator(HELP + "[open]").count() == 1
    page.locator(HELP + " summary").focus()
    page.keyboard.press("Space")
    page.locator(HELP + ":not([open])").wait_for()
    assert page.evaluate("() => document.activeElement.tagName") == "SUMMARY"
    page.reload()
    page.wait_for_selector(READY)
    assert page.locator(HELP).get_attribute("open") is None


# ------------------------------------------- Owner and Sharing filters (item 185)

OWNER_MENU = ROOT + " select.ea-owner-filter"
SHARING_MENU = ROOT + " select.ea-sharing-filter"


def _choose(page, menu, value, attr, expected):
    """Pick a value in a filter menu and wait for the grid drawn with it (data-owner-filter / data-sharing-filter)."""
    page.locator(menu).select_option(value)
    page.wait_for_function(
        "([attr, text]) => { const w = document.querySelector('#easyadmin-apps .ea-grid-wrap');"
        " return !!w && w.getAttribute(attr) === text; }", arg=[attr, expected])


def test_owner_and_sharing_filters_find_an_orphaned_and_a_private_object(open_view, macro, sandbox, sandbox_client):
    """An object shared with its app whose owner was deleted is found by "Owner no longer exists"; an admin's
    private object by Sharing "Private". Never makes a private object for the user it deletes: splunkd stops
    listing it and it cannot be deleted through REST afterwards (observed)."""
    orphan = macro()
    user, _password = sandbox.create_user(roles=["user"], label="easyadmin_ui_orphan")
    sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros/%s/acl" % q(orphan),
                           {"sharing": "app", "owner": user, "perms.read": "*", "perms.write": "admin"})
    sandbox_client.request("DELETE", "/services/authentication/users/%s" % q(user))
    # splunkd answers 400 (not 404) for a user that is gone, so the sandbox must not delete it again.
    sandbox.created.remove(("user", user))
    private = "easyadmin_ui_priv_%d" % int(time.time() * 1000)
    sandbox_client.request("POST", "/servicesNS/admin/search/admin/macros",
                           {"name": private, "definition": "index=_internal"})
    try:
        page = _open(open_view)
        assert page.locator(OWNER_MENU + " option").first.inner_text() == "Any owner"
        assert page.locator(OWNER_MENU + " option[value='missing']").inner_text() == "Owner no longer exists"
        assert page.locator(OWNER_MENU + ' option[value="user:%s"]' % user).inner_text() == user + " (no longer exists)"
        assert [o for o in page.locator(SHARING_MENU + " option").all_inner_texts()][:4] == [
            "Any sharing", "Private", "This app", "All apps"]
        _filter(page, "easyadmin_ui_")
        assert _object(page, "search", orphan).count() == 1 and _object(page, "search", private).count() == 1

        _choose(page, OWNER_MENU, "missing", "data-owner-filter", "missing")
        assert _object(page, "search", orphan).count() == 1
        assert _object(page, "search", private).count() == 0
        summary = page.locator(ROOT + " .ea-summary").inner_text()
        sentence = re.match(r"^Showing .*?\)\.", summary).group(0)
        assert sentence.startswith("Showing 1 app and 1 object (") and sentence.endswith(", owner no longer exists).")
        _wait_status(page, sentence)
        # The menu keeps focus-able state, and "Any owner" brings the private one back.
        _choose(page, OWNER_MENU, "any", "data-owner-filter", "any")
        assert _object(page, "search", private).count() == 1

        _choose(page, SHARING_MENU, "user", "data-sharing-filter", "user")
        assert _object(page, "search", private).count() == 1 and _object(page, "search", orphan).count() == 0
        # Both together: nothing is the orphan and private at once, and the page says what filters are on.
        _choose(page, OWNER_MENU, "missing", "data-owner-filter", "missing")
        text = page.locator(ROOT).inner_text()
        assert 'No objects match the filters: "easyadmin_ui_", owner no longer exists, sharing Private' in text
        _choose(page, OWNER_MENU, "any", "data-owner-filter", "any")
        _choose(page, SHARING_MENU, "any", "data-sharing-filter", "any")

        # A staged clone follows its source's owner: hidden (and counted) when the source is filtered out.
        _object(page, "search", orphan).locator(".ea-object-name").click()
        expand_panel_sections(page)
        page.locator(ROOT + ' .ea-panel button[data-fid="panel-clone"]').click()
        assert _object(page, "search", orphan + "_clone1").count() == 1
        _choose(page, OWNER_MENU, "missing", "data-owner-filter", "missing")
        assert _object(page, "search", orphan + "_clone1").count() == 1
        _choose(page, SHARING_MENU, "user", "data-sharing-filter", "user")
        assert _object(page, "search", orphan + "_clone1").count() == 0
        assert "1 staged clone is hidden by the filters." in page.locator(ROOT).inner_text()
    finally:
        try:
            sandbox_client.request("DELETE", "/servicesNS/admin/search/admin/macros/%s" % q(private))
        except SplunkError:
            pass


def test_a_long_owner_name_is_cut_short_and_shown_in_full_on_hover(open_view, macro, sandbox, sandbox_client, shot):
    """The Owner menu is capped at 200px, so a long name is cut short with an ellipsis; the chosen owner's whole
    name starts the menu's title, and "Any owner" takes it away again (the menu is not redrawn on a change)."""
    name = new_name("easyadmin_ui_owner") + "_" + "x" * 24
    assert len(name) >= 55, name
    user, _password = sandbox.create_user(roles=["user"], name=name)
    assert user == name
    shared = macro()
    sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros/%s/acl" % q(shared),
                           {"sharing": "app", "owner": user, "perms.read": "*", "perms.write": "admin"})
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    _choose(page, OWNER_MENU, "user:" + user, "data-owner-filter", "user:" + user)
    menu = page.locator(OWNER_MENU)
    expect(menu).to_have_attribute("title", re.compile("^" + re.escape("Owner: " + user + ". ")))
    assert menu.bounding_box()["width"] <= 200
    # The premise: the name does not fit in 200px, so only the title can show it all.
    fits = page.evaluate(
        "([text, el]) => { const c = document.createElement('canvas').getContext('2d');"
        " c.font = getComputedStyle(document.querySelector(el)).font; return c.measureText(text).width; }",
        [user, "#easyadmin-apps select.ea-owner-filter"])
    assert fits > 200, fits
    shot(page, "app_management_owner_menu_long")
    _choose(page, OWNER_MENU, "any", "data-owner-filter", "any")
    expect(menu).not_to_have_attribute("title", re.compile(re.escape(user)))
    expect(menu).to_have_attribute("title", re.compile("^Owner no longer exists: "))


def test_table_shift_click_ticks_a_range_and_shift_space_does_too(open_view, macro, shot):
    """Shift-click on a row's box ticks every row from the last box clicked; Shift+Space does the same."""
    # The first three share a suffix, so a filter can hide the fourth.
    for suffix in ("_range_row", "_range_row", "_range_row", ""):
        macro(suffix=suffix)
    page = _open(open_view)
    _filter(page, "easyadmin_ui_")
    _to_table(page)
    ticks = page.locator(TABLE + " tr.ea-row .ea-select")
    header = page.locator(TABLE + " .ea-select-shown")
    assert ticks.count() == 4, "the filter leaves the four objects this test made"
    _watch_redraws(page)
    ticks.nth(0).click()
    ticks.nth(2).click(modifiers=["Shift"])
    assert [ticks.nth(i).is_checked() for i in range(4)] == [True, True, True, False]
    assert _bar_text(page) == "3 objects selected"
    assert header.evaluate("n => n.indeterminate && !n.checked") is True
    assert _same_focus(page, ticks.nth(2)), "the box clicked keeps the keyboard"
    expect(page.locator(ROOT + ' [role="status"]')).to_contain_text("3 objects ticked; 3 objects selected.")
    # From the keyboard: Shift+Space on a focused box ranges from the anchor (row 0) to it, and the
    # box is ticked, so row 1 is ticked too; Shift+Space on a ticked box unticks the rows between.
    ticks.nth(1).focus()
    page.keyboard.press("Shift+Space")
    assert [ticks.nth(i).is_checked() for i in range(4)] == [False, False, True, False]
    assert _bar_text(page) == "1 object selected"
    expect(page.locator(ROOT + ' [role="status"]')).to_contain_text("2 objects unticked; 1 object selected.")
    assert _redraws(page)["grids"] == 0, "a range redraws nothing but the bar"
    shot(page, "app_management_table_range")
    # Clear selection leaves the anchor: the next Shift-click still ranges from row 0.
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()
    ticks.nth(3).click(modifiers=["Shift"])
    assert [ticks.nth(i).is_checked() for i in range(4)] == [True, True, True, True]
    # A filter that would leave one of them out takes none of the ticked rows away (#358): the range sees all four.
    _filter(page, "_range_row")
    assert ticks.count() == 4
    ticks.nth(2).click(modifiers=["Shift"])
    assert _bar_text(page) == "1 object selected"
    _wait_status(page, "3 objects unticked; 1 object selected.")
    ticks.nth(2).click(modifiers=["Shift"])
    _wait_status(page, "3 objects ticked; 4 objects selected.")
    _filter(page, "easyadmin_ui_")
    # The Boxes view keeps single clicks.
    page.locator(VIEW_BOXES).click()
    page.wait_for_selector(READY)
    assert page.locator(ROOT + " .ea-object .ea-select:checked").count() == 4
